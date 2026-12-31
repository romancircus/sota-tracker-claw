"""Metadata-only open + closed model discovery, multi-axis ranking, and techniques.

No weights downloaded, no remote code executed, no prompts sent, no production approval.
Stdlib-only, Python >= 3.9 compatible.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import tempfile
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlencode, urlparse
from urllib.request import Request

try:
    from scripts._http_transport import (
        DEFAULT_CONNECT_TIMEOUT,
        DEFAULT_MAX_RETRIES,
        DEFAULT_READ_TIMEOUT,
        DEFAULT_TLS_HANDSHAKE_TIMEOUT,
        MAX_JSON_BYTES,
        build_safe_opener,
        get_github_token,
        http_get,
        redact_secrets,
    )
except ImportError:
    _SCRIPT_DIR = str(Path(__file__).resolve().parent)
    if _SCRIPT_DIR not in sys.path:
        sys.path.insert(0, _SCRIPT_DIR)
    from _http_transport import (  # type: ignore[no-redef]
        DEFAULT_CONNECT_TIMEOUT,
        DEFAULT_MAX_RETRIES,
        DEFAULT_READ_TIMEOUT,
        DEFAULT_TLS_HANDSHAKE_TIMEOUT,
        MAX_JSON_BYTES,
        build_safe_opener,
        get_github_token,
        http_get,
        redact_secrets,
    )

# Module-level urlopen reference preserved so unit tests can monkeypatch media.urlopen.
urlopen = urllib.request.urlopen

ROOT = Path(__file__).resolve().parents[1]
ALLOWED_HOSTS = frozenset(
    {
        "huggingface.co",
        "datasets-server.huggingface.co",
        "openrouter.ai",
        "fal.ai",
        "raw.githubusercontent.com",
        "api.github.com",
    }
)

MEDIA = {
    "image-text-to-image": ["edit", "editorial", "anime"],
    "text-to-image": ["photo", "editorial", "product", "anime"],
    "image-to-image": ["edit"],
    "text-to-video": ["t2v", "multishot"],
    "image-to-video": ["i2v", "multishot"],
    "image-text-to-video": ["t2v", "i2v", "multishot", "video_edit"],
    "video-to-video": ["video_edit", "upscale"],
    "mask-generation": ["segment"],
}
EXPORT = {
    "image_gen": "text-to-image",
    "image_edit": "image-to-image",
    "video": "text-to-video",
}
PUBLISHERS = {
    "Qwen",
    "OpenMOSS-Team",
    "HiDream-ai",
    "meituan-longcat",
    "zai-org",
    "MiniMaxAI",
    "ideogram-ai",
    "krea",
    "Lightricks",
    "black-forest-labs",
    "Wan-AI",
    "Tongyi-MAI",
    "stabilityai",
    "tencent",
    "ByteDance",
    "ByteDance-Seed",
    "Efficient-Large-Model",
    "sand-ai",
    "nvidia",
    "FastVideo",
    "Comfy-Org",
    "kandinskylab",
    "facebook",
    "briaai",
    "inclusionAI",
    "stepfun-ai",
}

RESEARCH = {
    "edit": "image-to-image",
    "anime": "text-to-image",
    "editorial": "text-to-image",
    "photo": "text-to-image",
    "product": "text-to-image",
    "t2v": "text-to-video",
    "i2v": "image-to-video",
    "multishot": "image-to-video",
    "video_edit": "video-to-video",
    "upscale": "video-to-video",
    "segment": "mask-generation",
    "pose": "text-to-image",
    "llm": "text-generation",
    "engineering": "text-generation",
    "automation": "text-generation",
    "tts": "text-to-speech",
    "stt": "automatic-speech-recognition",
}
TASKS = {
    **MEDIA,
    "text-generation": ["llm", "engineering", "automation"],
    "image-text-to-text": ["llm", "automation"],
    "text-to-speech": ["tts"],
    "automatic-speech-recognition": ["stt"],
}
SPECIALISTS = {
    "text-to-image": (
        "Qwen",
        "Tongyi-MAI",
        "OpenMOSS-Team",
        "black-forest-labs",
        "HiDream-ai",
        "MiniMaxAI",
        "tencent",
        "nvidia",
        "briaai",
        "stabilityai",
        "meituan-longcat",
        "ideogram-ai",
        "krea",
        "zai-org",
    ),
    "image-to-image": (
        "Qwen",
        "black-forest-labs",
        "HiDream-ai",
        "tencent",
        "meituan-longcat",
        "Comfy-Org",
    ),
    "text-to-video": (
        "Wan-AI",
        "Lightricks",
        "tencent",
        "Efficient-Large-Model",
        "sand-ai",
        "FastVideo",
        "Comfy-Org",
        "kandinskylab",
    ),
    "image-to-video": (
        "Wan-AI",
        "Lightricks",
        "tencent",
        "Efficient-Large-Model",
        "sand-ai",
        "FastVideo",
        "Comfy-Org",
        "kandinskylab",
    ),
    "image-text-to-video": ("MiniMaxAI", "Wan-AI", "Lightricks", "tencent"),
    "video-to-video": ("ByteDance-Seed", "Comfy-Org", "Wan-AI", "Lightricks", "MiniMaxAI"),
    "mask-generation": ("facebook", "Comfy-Org"),
    "text-generation": ("Qwen", "mistralai", "deepseek-ai", "openai", "google", "zai-org"),
    "text-to-speech": ("Qwen", "ResembleAI", "hexgrad"),
    "automatic-speech-recognition": ("openai", "Qwen", "nvidia", "mistralai"),
}
PUBLISHER_IDS = PUBLISHERS.union(*SPECIALISTS.values())
_PUBLISHER_IDS_CF = {p.casefold() for p in PUBLISHER_IDS}

_QUANT_RE = re.compile(
    r"(?:^|[-_.])(nvfp4|fp8|fp4|int4|int8|gguf|awq|gptq|w4a4|w8a8|exl2|bnb)(?:$|[-_.])",
    re.IGNORECASE,
)
_DEV_VARIANT_RE = re.compile(
    r"(?:^|[-_.])(dev|pretrain|preview|training)(?:[-_.]\d+)?(?:$|[-_.])",
    re.IGNORECASE,
)
_UTILITY_RE = re.compile(
    r"(?:^|[-_.])(decoder|vae|encoder|prompt[-_]?refine|controlnet|upscal\w*|imagesr|super[-_]?res\w*|face[-_]?swap|faceswap|rmbg|birefnet|layered|design[-_]?layer|inpaint\w*|outpaint\w*|embed\w*|rerank\w*|pe[-_]?(?:t2i|i2i)?)(?:$|[-_.])",
    re.IGNORECASE,
)
_LLM_TOY_OR_GUARD_RE = re.compile(
    r"(?:^|[-_.])(circuit[-_]?sparsity|safeguard|guard|shield|reward|agentworld|ocr)(?:$|[-_.])",
    re.IGNORECASE,
)
_BASE_ONLY_RE = re.compile(r"(?:^|[-_.])(base|pretrain)(?:$|[-_.])", re.IGNORECASE)
_FAST_VARIANT_RE = re.compile(
    r"(?:^|[-_./])(flash|lite|highspeed|mini|turbo|fast|schnell|lightning|distill(?:ed)?)(?:$|[-_./])",
    re.IGNORECASE,
)
_EXCLUDED_LEGACY_RE = re.compile(
    r"(?:^|[-_./])("
    r"mistral[-_]?7b|llama[-_]?2|flux\.1[-_]?(?:dev|schnell)|"
    r"stable[-_]?diffusion[-_]?(?:v?1\.5|v?2\.[01]|xl)|sd[-_]?(?:1\.5|2\.[01])|sdxl|"
    r"(?:long)?animatediff|stable[-_]?video[-_]?diffusion|svd[-_]?(?:xt|img2vid)|"
    r"ip[-_]?adapter|(?:flux\.1[-_]?)?redux(?:[-_]?dev)?|"
    r"bagel(?:[-_][0-9a-z]+)?|omnigen[-_]?2|tortoise[-_]?tts"
    r")(?:$|[-_./])",
    re.IGNORECASE,
)
_ENGINEERING_RE = re.compile(
    r"(?:^|[-_.])(coder|code|codestral|devstral|swe|starcoder|qwen.*coder)(?:$|[-_.])",
    re.IGNORECASE,
)
_AUTOMATION_RE = re.compile(
    r"(?:^|[-_.])(agent|tool|gui|computer[-_]?use|ui[-_]?tars|operator|function|instruct|vl)(?:$|[-_.])",
    re.IGNORECASE,
)
_LICENSE_FILE_RE = re.compile(
    r"^(?:license|licence|copying)(?:\.(?:md|txt|rst))?$",
    re.IGNORECASE,
)
_HOSTED_UTILITY_RE = re.compile(
    r"(?:^|[-_./])(remove[-_]?background|upscal\w*|panorama|video[-_]?edit|avatar|lipsync|layerize|vectorize|draft[-_]?to[-_]?video)(?:$|[-_./])",
    re.IGNORECASE,
)
_HOSTED_MUSIC_RE = re.compile(
    r"(?:^|[-_./])(lyria|music|suno|udio|riffusion|song|ace[-_]?step)(?:$|[-_./])",
    re.IGNORECASE,
)
_HOSTED_ROUTER_RE = re.compile(
    r"(?:^|[-_./])(router|auto|switch)(?:$|[-_./])",
    re.IGNORECASE,
)
_HOSTED_ASR_RE = re.compile(
    r"(?:^|[-_./])(whisper|transcribe|scribe|asr|stt|voxtral|speech[-_]?to[-_]?text)(?:$|[-_./])",
    re.IGNORECASE,
)

PERMISSIVE_LICENSES = {
    "apache-2.0",
    "mit",
    "bsd-3-clause",
    "bsd-2-clause",
    "isc",
    "cc0-1.0",
}
UNKNOWN_LICENSES = {"", "unknown", "none", "unspecified"}
STANDARD_LICENSE_URLS = (
    "https://www.apache.org/licenses/",
    "https://opensource.org/licenses/",
    "https://spdx.org/licenses/",
)

UPDATES = {
    "comfyui": "Comfy-Org/ComfyUI/releases",
    "diffusers": "huggingface/diffusers/releases",
    "workflows": "Comfy-Org/workflow_templates/commits",
    "community": "comfyanonymous/ComfyUI_examples/commits",
}
COMFY_WORKFLOW_TEMPLATES_URL = (
    "https://raw.githubusercontent.com/Comfy-Org/workflow_templates/main/templates/index.json"
)
HOSTED_URLS = {
    "openrouter-images": "https://openrouter.ai/api/v1/images/models",
    "openrouter-videos": "https://openrouter.ai/api/v1/videos/models",
}
HOSTED_TASK_SOURCES = {
    "edit": ("openrouter-images", "https://openrouter.ai/api/v1/images/models"),
    "anime": ("openrouter-images", "https://openrouter.ai/api/v1/images/models"),
    "editorial": ("openrouter-images", "https://openrouter.ai/api/v1/images/models"),
    "photo": ("openrouter-images", "https://openrouter.ai/api/v1/images/models"),
    "product": ("openrouter-images", "https://openrouter.ai/api/v1/images/models"),
    "t2v": ("openrouter-videos", "https://openrouter.ai/api/v1/videos/models"),
    "i2v": ("openrouter-videos", "https://openrouter.ai/api/v1/videos/models"),
    "multishot": ("openrouter-videos", "https://openrouter.ai/api/v1/videos/models"),
    "video_edit": ("openrouter-videos", "https://openrouter.ai/api/v1/videos/models"),
    "upscale": ("openrouter-videos", "https://openrouter.ai/api/v1/videos/models"),
    "llm": ("openrouter-models", "https://openrouter.ai/api/v1/models"),
    "engineering": ("openrouter-models", "https://openrouter.ai/api/v1/models"),
    "automation": ("openrouter-models", "https://openrouter.ai/api/v1/models"),
    "tts": ("openrouter-models", "https://openrouter.ai/api/v1/models"),
    "stt": ("openrouter-models", "https://openrouter.ai/api/v1/models"),
}

LMARENA_TASK_CONFIGS: dict[str, tuple[str, str | None]] = {
    "edit": ("image_edit", None),
    "anime": ("text_to_image", "cartoon"),
    "photo": ("text_to_image", "photorealistic"),
    "product": ("text_to_image", "commercial_design"),
    "editorial": ("text_to_image", "text_rendering"),
    "t2v": ("text_to_video", None),
    "i2v": ("image_to_video", None),
    "multishot": ("image_to_video", None),
    "video_edit": ("video_edit", None),
    "llm": ("text", None),
    "engineering": ("text", None),
    "automation": ("text", None),
}

FAL_TASK_URLS: dict[str, list[tuple[str, str]]] = {
    "edit": [
        ("fal-ideogram", "https://fal.ai/api/models?limit=15&keywords=ideogram"),
        ("fal-flux", "https://fal.ai/api/models?limit=15&keywords=flux-3.1"),
    ],
    "photo": [
        ("fal-ideogram", "https://fal.ai/api/models?limit=15&keywords=ideogram"),
    ],
    "editorial": [
        ("fal-ideogram", "https://fal.ai/api/models?limit=15&keywords=ideogram"),
        ("fal-recraft", "https://fal.ai/api/models?limit=15&keywords=recraft"),
    ],
    "product": [
        ("fal-ideogram", "https://fal.ai/api/models?limit=15&keywords=ideogram"),
    ],
    "t2v": [
        ("fal-kling", "https://fal.ai/api/models?limit=15&keywords=kling"),
        ("fal-pixverse", "https://fal.ai/api/models?limit=15&keywords=pixverse"),
    ],
    "i2v": [
        ("fal-kling", "https://fal.ai/api/models?limit=15&keywords=kling"),
        ("fal-pixverse", "https://fal.ai/api/models?limit=15&keywords=pixverse"),
    ],
    "multishot": [
        ("fal-kling", "https://fal.ai/api/models?limit=15&keywords=kling"),
        ("fal-pixverse", "https://fal.ai/api/models?limit=15&keywords=pixverse"),
    ],
    "tts": [
        ("fal-elevenlabs", "https://fal.ai/api/models?limit=15&keywords=elevenlabs"),
    ],
    "stt": [
        ("fal-elevenlabs", "https://fal.ai/api/models?limit=15&keywords=elevenlabs"),
    ],
}

# Fallback short list if data/techniques.json is unavailable.
TECHNIQUES_BY_TASK: dict[str, list[str]] = {
    "edit": [
        "Reference isolation and neutral-background preprocessing before editing",
        "Structural conditioning (Canny/Depth/Pose ControlNet) when silhouette IoU > 0.92",
        "Sweep full-step CFG vs distilled 4-8 step Lightning/Turbo LoRAs",
    ],
    "anime": [
        "Style-locked turnaround and expression sheets on flat neutral grounds",
        "Keep private/unreleased IP 100% local open-source on solapsvs RTX 5090",
    ],
    "editorial": [
        "Two-stage workflow: high-aesthetic Stage-1 generator into deterministic Stage-2 archival print/upscale engine",
    ],
    "photo": [
        "Native high-resolution or two-stage SeedVR2 neural upscaling on matched seeds",
    ],
    "product": [
        "Multi-reference product preservation with native transparent-background or SAM3.1 mask isolation",
    ],
    "t2v": [
        "Combine SageAttention + TeaCache on Blackwell sm_120 with NAG/FETA/SLG guidance checks",
        "Compare native A/V sync (LTX-2.5, MiniMax H3, Seedance 2.6, Veo 3.1) against silent video + foley",
    ],
    "i2v": [
        "First-frame and last-frame keyframe interpolation (MiniMax H3 fl2va, Seedance 2.6, Kling 4.5, Veo 3.1)",
    ],
    "multishot": [
        "First-frame + last-frame shot continuity chaining with matched seeds and camera-control LoRAs",
    ],
    "video_edit": [
        "Structural IC-LoRA / reference-to-video conditioning (MiniMax H3, LTX-2.5 IC-LoRAs)",
    ],
    "upscale": [
        "Stage-2 neural super-resolution via SeedVR2-7B INT8 (stills) or RelayVSR x2/x4 / FLUX Video Upscale V2 (video)",
    ],
    "segment": [
        "Zero-shot mask isolation via SAM3.1 multiplex before edit or compositing pipelines",
    ],
    "pose": [
        "Wholebody skeleton extraction via SDPose before ControlNet / character animation",
    ],
    "llm": [
        "Verify installed SDK/library versions with context7 + official docs before writing integration code",
    ],
    "engineering": [
        "Pair coding models with deterministic tests, type checks, and linters rather than prose confidence",
    ],
    "automation": [
        "Enforce explicit tool schemas, dry-run validation, and spend/action gates on agentic workflows",
    ],
    "tts": [
        "Voice-design / zero-shot voice cloning checks with pronunciation QA on domain terms",
    ],
    "stt": [
        "Benchmark word error rate on domain jargon and accented speech before replacing the incumbent",
    ],
}

COVERAGE_NOTE = (
    "Open-source candidates come from live Hugging Face public APIs enriched with live LMArena "
    "Elo rankings (lmarena-ai/leaderboard-dataset), live ComfyUI official workflow templates "
    "(Comfy-Org/workflow_templates), and dated Artificial Analysis / RTX 5090 snapshot metadata. "
    "Closed-source/hosted candidates combine OpenRouter public image/video/model catalogs (with "
    "pricing joins) and fal.ai's public catalog (covering Kling 4.5, PixVerse V7, Ideogram 4.6, "
    "ElevenLabs v4). Direct-only ecosystems (Midjourney v7, Reve 2.1, Adobe Firefly) appear in "
    "direct_only_candidates from the staleness-gated snapshot."
)

URLS = {
    k: f"https://huggingface.co/api/models?pipeline_tag={k}&sort=trendingScore&direction=-1&limit=25&full=true&cardData=true"
    for k in MEDIA
}
URLS.update(
    {k: "https://api.github.com/repos/" + v + "?per_page=5" for k, v in UPDATES.items()}
)
URLS.update(HOSTED_URLS)
URLS.update(
    {
        publisher: f"https://huggingface.co/api/models?author={publisher}&sort=createdAt&direction=-1&limit=30&full=true&cardData=true"
        for publisher in sorted(PUBLISHERS)
    }
)


def _find_data_file(filename: str) -> Path | None:
    """Locate structured JSON registries in either sota-tracker-claw/data or skill/references."""
    for subdir in ("data", "references"):
        cand = ROOT / subdir / filename
        if cand.is_file():
            return cand
    return None


def _load_json_data(filename: str) -> dict[str, Any]:
    path = _find_data_file(filename)
    if path is None:
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except (OSError, ValueError):
        return {}


_ALIASES_CACHE: dict[str, Any] | None = None
_BENCHMARKS_CACHE: dict[str, Any] | None = None
_TECHNIQUES_CACHE: dict[str, Any] | None = None
_ALIAS_INDEX_CACHE: tuple[int, dict[str, dict[str, Any]]] | None = None
_EXCLUSIONS_CACHE: tuple[int, list[tuple[str, re.Pattern[str], str]]] | None = None
_USE_HTTP_CACHE: bool = True
_COMPILED_CACHE_DIR = Path.home() / ".cache/sota-advisor/compiled"


def load_aliases() -> dict[str, Any]:
    global _ALIASES_CACHE
    if _ALIASES_CACHE is None:
        _ALIASES_CACHE = _load_json_data("model-aliases.json")
    return _ALIASES_CACHE


def load_benchmarks_snapshot() -> dict[str, Any]:
    global _BENCHMARKS_CACHE
    if _BENCHMARKS_CACHE is None:
        _BENCHMARKS_CACHE = _load_json_data("benchmarks-snapshot.json")
    return _BENCHMARKS_CACHE


def load_techniques_registry() -> dict[str, Any]:
    global _TECHNIQUES_CACHE
    if _TECHNIQUES_CACHE is None:
        _TECHNIQUES_CACHE = _load_json_data("techniques.json")
    return _TECHNIQUES_CACHE


def _norm_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(text or "").casefold())


def _compiled_exclusions() -> list[tuple[str, re.Pattern[str], str]]:
    global _EXCLUSIONS_CACHE
    aliases = load_aliases()
    cache_id = id(aliases)
    if _EXCLUSIONS_CACHE is not None and _EXCLUSIONS_CACHE[0] == cache_id:
        return _EXCLUSIONS_CACHE[1]
    out: list[tuple[str, re.Pattern[str], str]] = [
        ("legacy-policy", _EXCLUDED_LEGACY_RE, "Excluded legacy model family")
    ]
    for entry in aliases.get("exclusions") or []:
        if not isinstance(entry, dict) or not entry.get("pattern"):
            continue
        try:
            out.append(
                (
                    str(entry.get("id") or "exclusion"),
                    re.compile(str(entry["pattern"]), re.IGNORECASE),
                    str(entry.get("reason") or "Excluded by policy"),
                )
            )
        except re.error:
            continue
    _EXCLUSIONS_CACHE = (cache_id, out)
    return out


def is_excluded_model(ident: str, name: str = "") -> tuple[bool, str | None]:
    """Hard policy exclusion gate (matches SKILL.md exclusions + model-aliases.json)."""
    haystacks = [str(ident or ""), str(name or "")]
    for _eid, pat, reason in _compiled_exclusions():
        for text in haystacks:
            if text and pat.search(text):
                return True, reason
    return False, None


def _alias_index() -> dict[str, dict[str, Any]]:
    """Build normalized lookup map from any known ID/name -> alias record (memoized)."""
    global _ALIAS_INDEX_CACHE
    aliases = load_aliases()
    cache_id = id(aliases)
    if _ALIAS_INDEX_CACHE is not None and _ALIAS_INDEX_CACHE[0] == cache_id:
        return _ALIAS_INDEX_CACHE[1]
    idx: dict[str, dict[str, Any]] = {}
    for entry in aliases.get("models") or []:
        if not isinstance(entry, dict):
            continue
        keys: list[str] = []
        if entry.get("canonical_id"):
            keys.append(str(entry["canonical_id"]))
        for field in ("hf_ids", "lmarena_names", "aa_names", "openrouter_ids", "fal_ids"):
            for val in entry.get(field) or []:
                if isinstance(val, str) and val:
                    keys.append(val)
        for k in keys:
            idx[k.casefold()] = entry
            idx[_norm_key(k)] = entry
    _ALIAS_INDEX_CACHE = (cache_id, idx)
    return idx


def resolve_alias(ident: str, name: str = "") -> dict[str, Any] | None:
    idx = _alias_index()
    for candidate in (ident, name, ident.split("/", 1)[-1] if "/" in ident else ""):
        if not candidate:
            continue
        hit = idx.get(candidate.casefold()) or idx.get(_norm_key(candidate))
        if hit is not None:
            return hit
    return None


def snapshot_staleness_status(snapshot: dict[str, Any]) -> dict[str, Any]:
    verified_at = snapshot.get("verified_at")
    max_age = int(snapshot.get("max_age_days") or 14)
    if not verified_at:
        return {"verified_at": None, "age_days": None, "max_age_days": max_age, "stale": True}
    try:
        dt = datetime.fromisoformat(str(verified_at).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        age_days = max(0, (datetime.now(timezone.utc) - dt).days)
        return {
            "verified_at": str(verified_at),
            "age_days": age_days,
            "max_age_days": max_age,
            "stale": age_days > max_age,
        }
    except ValueError:
        return {"verified_at": str(verified_at), "age_days": None, "max_age_days": max_age, "stale": True}


def load_solapsvs_inventory(inventory_path: Path | None = None) -> tuple[set[str], dict[str, Any]]:
    """Load optional read-only solapsvs-media-probe JSON inventory if available."""
    candidates: list[Path] = []
    if inventory_path is not None:
        candidates.append(inventory_path)
    else:
        default_cache = Path.home() / ".cache/mmfx/solapsvs-inventory.json"
        if default_cache.is_file():
            candidates.append(default_cache)
    tokens: set[str] = set()
    for path in candidates:
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return set(), {"loaded": False, "source": str(path), "reason": "unreadable"}
        if not isinstance(raw, dict):
            continue
        incomplete_prefixes: list[str] = []
        models_block = raw.get("models")
        if isinstance(models_block, dict):
            for anom in models_block.get("anomalies") or []:
                if (
                    isinstance(anom, dict)
                    and anom.get("issue") == "incomplete_no_transformer_weights"
                    and isinstance(anom.get("relpath"), str)
                    and anom["relpath"].strip()
                ):
                    incomplete_prefixes.append(anom["relpath"].strip().strip("/").casefold())

        def _is_incomplete(val: str) -> bool:
            norm = val.strip().strip("/").casefold()
            return any(
                norm == pref or norm.startswith(pref + "/")
                for pref in incomplete_prefixes
            )

        def _add_token(val: str, bucket: str = "") -> None:
            cleaned = val.strip()
            if not cleaned:
                return
            full = f"{bucket}/{cleaned}" if bucket and not cleaned.startswith(f"{bucket}/") else cleaned
            if _is_incomplete(cleaned) or _is_incomplete(full):
                return
            tokens.add(cleaned.casefold())
            if full != cleaned:
                tokens.add(full.casefold())
            base = Path(cleaned).name.casefold()
            if base:
                tokens.add(base)

        # Extract model filenames/ids from solapsvs-media-probe JSON or flat inventory schemas
        def _collect(obj: Any, bucket: str = "") -> None:
            if isinstance(obj, str):
                _add_token(obj, bucket)
            elif isinstance(obj, list):
                for item in obj:
                    _collect(item, bucket)
            elif isinstance(obj, dict):
                if obj.get("status") not in (None, "ok") or obj.get("bytes") == 0:
                    return
                for fk in ("relpath", "filename", "path", "name", "id", "canonical_id"):
                    val = obj.get(fk)
                    if isinstance(val, str):
                        _add_token(val, bucket)
                buckets = obj.get("buckets")
                if isinstance(buckets, dict):
                    for bname, bitems in buckets.items():
                        _collect(bitems, str(bname))
                for ck in (
                    "models",
                    "artifacts",
                    "files",
                    "items",
                    "checkpoints",
                    "diffusion_models",
                    "unet",
                    "loras",
                    "upscale",
                    "frame_interpolation",
                    "unlimited_svg",
                    "image",
                    "video",
                ):
                    if ck in obj:
                        _collect(obj[ck], ck if ck not in ("models", "artifacts", "files", "items") else bucket)

        _collect(raw)
        return tokens, {"loaded": True, "source": str(path), "artifact_tokens": len(tokens)}
    return set(), {"loaded": False, "source": None, "artifact_tokens": 0}


def is_installed_on_solapsvs(
    ident: str, alias: dict[str, Any] | None, inv_tokens: set[str]
) -> bool:
    if not inv_tokens:
        return False
    patterns: list[str] = []
    if alias:
        patterns.extend(str(p).casefold() for p in (alias.get("solapsvs_patterns") or []))
    repo_slug = ident.split("/", 1)[-1].casefold()
    if repo_slug:
        patterns.append(repo_slug)
        patterns.append(repo_slug.replace("-", "_"))
    for pat in patterns:
        if not pat or len(pat) < 4:
            continue
        if any(pat in tok for tok in inv_tokens):
            return True
    return False


def _open_url(req: Request, timeout: float = DEFAULT_READ_TIMEOUT) -> Any:
    """Backwards-compatible helper respecting monkeypatched media.urlopen."""
    if urlopen is not urllib.request.urlopen:
        return urlopen(req, timeout=timeout)
    return build_safe_opener(allowed_hosts=ALLOWED_HOSTS).open(req, timeout=timeout)


_GH_TOKEN_LOCK = threading.Lock()
_GH_TOKEN_CACHE: dict[tuple[bool, str, str], tuple[str | None, str]] = {}


def _resolve_github_token(*, use_gh_cli: bool) -> tuple[str | None, str]:
    # WHY: Hold _GH_TOKEN_LOCK across lookup so concurrent ThreadPoolExecutor workers invoke gh CLI at most once.
    env_gh = (os.environ.get("GITHUB_TOKEN") or "").strip()
    env_alt = (os.environ.get("GH_TOKEN") or "").strip()
    cache_key = (bool(use_gh_cli), env_gh, env_alt)
    with _GH_TOKEN_LOCK:
        cached = _GH_TOKEN_CACHE.get(cache_key)
        if cached is not None:
            return cached
        resolved = get_github_token(use_gh_cli=use_gh_cli)
        _GH_TOKEN_CACHE[cache_key] = resolved
        return resolved


def fetch(k: str, urls: dict[str, str] = URLS, errors: dict[str, str] | None = None) -> list[Any]:
    url = urls[k]
    github_token: str | None = None
    if url.startswith("https://api.github.com/"):
        # WHY: Use gh CLI auth only on real network calls (never mocked urlopen) to avoid shared-IP 60 req/hr 403s.
        github_token, _ = _resolve_github_token(
            use_gh_cli=(urlopen is urllib.request.urlopen)
        )
    reason = "network error"
    try:
        _, _, _, raw = http_get(
            url,
            accept="application/json",
            user_agent="media-discovery/2 (read-only metadata)",
            max_bytes=MAX_JSON_BYTES,
            timeout=DEFAULT_READ_TIMEOUT,
            connect_timeout=DEFAULT_CONNECT_TIMEOUT,
            tls_handshake_timeout=DEFAULT_TLS_HANDSHAKE_TIMEOUT,
            max_retries=DEFAULT_MAX_RETRIES,
            allowed_hosts=ALLOWED_HOSTS,
            github_token=github_token,
            urlopen_fn=urlopen if urlopen is not urllib.request.urlopen else None,
            use_cache=(_USE_HTTP_CACHE and urlopen is urllib.request.urlopen),
        )
        payload = json.loads(raw.decode("utf-8"))
        if isinstance(payload, dict):
            if isinstance(payload.get("data"), list):
                items = payload["data"]
            elif isinstance(payload.get("rows"), list):
                items = [
                    r.get("row", r) if isinstance(r, dict) else r
                    for r in payload["rows"]
                ]
            elif isinstance(payload.get("items"), list):
                items = payload["items"]
            else:
                items = None
        else:
            items = payload
        if isinstance(items, list) and items:
            return items
        reason = "no matches" if items == [] else "invalid payload"
    except HTTPError as exc:
        reason = f"HTTP {exc.code}"
    except OSError:
        reason = "network error"
    except ValueError as exc:
        msg = redact_secrets(str(exc), github_token)
        reason = "response too large" if "byte cap" in msg else "invalid payload"
    if errors is not None:
        errors[k] = reason
    return []


def _load_cache(path: Path) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    if not path.exists() or not path.is_file():
        return {}, warnings
    try:
        data = json.loads(path.read_bytes())
        if not isinstance(data, dict):
            raise ValueError("cache root must be object")
    except (OSError, ValueError):
        return {}, ["cache unreadable or invalid"]
    checked_at = data.get("checked_at")
    if checked_at is not None:
        try:
            ts = datetime.fromisoformat(str(checked_at).replace("Z", "+00:00"))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            age = datetime.now(timezone.utc) - ts
            if age < timedelta():
                warnings.append("cache timestamp invalid (future)")
            elif age > timedelta(hours=36):
                warnings.append("cache stale (>36h)")
        except ValueError:
            warnings.append("cache timestamp invalid")
    return data, warnings


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    if path == Path(os.devnull):
        return
    text = json.dumps(payload, indent=2)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("cache output must be a regular file")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(text)
            tmp.close()
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def is_gated(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().casefold() not in {"", "false", "0", "no", "none"}
    return bool(value)


def normalize_licenses(value: Any) -> set[str]:
    terms = value if isinstance(value, list) else [value]
    return {
        str(t).strip().casefold()
        for t in terms
        if t is not None and str(t).strip().casefold() not in UNKNOWN_LICENSES
    }


def restriction_signal(terms: set[str]) -> bool:
    return "other" in terms or any(
        token in term
        for term in terms
        for token in (
            "non-commercial",
            "noncommercial",
            "-nc",
            "-nd",
            "non-production",
            "research",
            "community",
            "kommunity",
            "territor",
        )
    )


def _list_tags(item: dict[str, Any]) -> list[str]:
    raw = item.get("tags")
    if not isinstance(raw, list):
        return []
    return [t for t in raw if isinstance(t, str)]


def downloads(value: Any) -> int:
    # Public statistics are optional and do not prove model quality.
    return value if type(value) is int and value > 0 else 0


def base_models_for(item: dict[str, Any], card: dict[str, Any], tags: list[str]) -> list[str]:
    raw = card.get("base_model")
    found = (
        list(raw) if isinstance(raw, list) else ([raw] if isinstance(raw, str) else [])
    )
    for tag in tags:
        if tag.startswith("base_model:"):
            found.append(tag.split(":", 2)[-1])
    return [b.strip() for b in found if isinstance(b, str) and b.strip()]


def is_quantized_repo(ident: str, card: dict[str, Any], tags: list[str], lib: str) -> bool:
    repo_name = ident.split("/", 1)[-1]
    relation = str(card.get("base_model_relation") or "").strip().casefold()
    lower_tags = {t.casefold() for t in tags}
    return (
        relation == "quantized"
        or lib in {"model optimizer", "llama.cpp"}
        or any(t.startswith("base_model:quantized:") for t in lower_tags)
        or bool(lower_tags & {"quantized", "gguf", "nvfp4", "awq", "gptq", "exl2"})
        or bool(_QUANT_RE.search(repo_name))
    )


def tasks_for(item: dict[str, Any], pipeline: str) -> list[str]:
    tasks = set(TASKS.get(pipeline, ()))
    lower_tags = {t.casefold() for t in _list_tags(item)}
    repo_name = str(item.get("id") or "").split("/", 1)[-1].casefold()
    if pipeline in {
        "text-to-image",
        "image-text-to-image",
        "image-to-image",
        "any-to-any",
    } and ("image-editing" in lower_tags or "image-to-image" in lower_tags):
        tasks.add("edit")
    if pipeline in {"text-to-video", "image-to-video", "image-text-to-video"}:
        if "image-to-video" in lower_tags or "ti2v" in repo_name or "i2v" in repo_name:
            tasks.update({"i2v", "multishot"})
        if "text-to-video" in lower_tags or "ti2v" in repo_name or "t2v" in repo_name:
            tasks.update({"t2v", "multishot"})
        if "video-to-video" in lower_tags:
            tasks.add("video_edit")
    if pipeline == "video-to-video":
        if any(k in repo_name for k in ("vsr", "seedvr", "upscal", "super-res")):
            tasks.add("upscale")
        if "animate" in repo_name:
            tasks.update({"i2v", "video_edit"})
    if "sdpose" in repo_name or "pose" in lower_tags:
        tasks.add("pose")
    if "sam3" in repo_name or "mask-generation" in lower_tags:
        tasks.add("segment")
    return sorted(tasks)


def task_fit_score(item: dict[str, Any], row: dict[str, Any], task: str) -> tuple[bool, int]:
    """Return (is_mismatch, fit_score) separating hard mismatches from soft variant preferences."""
    repo_name = row["id"].split("/", 1)[-1].casefold()
    tags = _list_tags(item)
    lower_tags = {t.casefold() for t in tags}
    card = item.get("cardData") if isinstance(item.get("cardData"), dict) else {}
    lib = str(item.get("library_name") or "").strip().casefold()
    pt = str(item.get("pipeline_tag") or "").strip().casefold()
    is_utility_task = task in {"upscale", "segment", "pose"}
    excluded, _ = is_excluded_model(row["id"])
    mismatch = excluded or (bool(_UTILITY_RE.search(repo_name)) and not is_utility_task)
    score = -5 if excluded else 0
    if is_quantized_repo(row["id"], card, tags, lib):
        score -= 2
        if row["evidence"] != "publisher":
            mismatch = True
    if _DEV_VARIANT_RE.search(repo_name):
        score -= 2
    if task == "edit":
        if (
            pt == "image-to-image"
            or "image-editing" in lower_tags
            or "edit" in repo_name
        ):
            score += 2
        elif pt == "image-text-to-image":
            score += 1
        if _BASE_ONLY_RE.search(repo_name):
            score -= 2
        if any(k in repo_name for k in ("turbo", "lightning", "schnell")):
            score -= 1
    elif task == "anime":
        if any(k in repo_name for k in ("anime", "manga", "illustrat")) or bool(
            lower_tags & {"anime", "manga", "illustration"}
        ):
            score += 2
        elif "photorealistic" in lower_tags or "photo" in repo_name:
            score -= 2
    elif task in {"photo", "product"}:
        if "photorealistic" in lower_tags or "photo" in repo_name:
            score += 1
        if task == "product" and (
            pt == "image-text-to-image"
            or "image-editing" in lower_tags
            or any(k in repo_name for k in ("edit", "kontext", "product"))
        ):
            score += 1
        if any(k in repo_name for k in ("anime", "manga")) or bool(
            lower_tags & {"anime", "manga"}
        ):
            mismatch = True
            score -= 2
    elif task == "editorial":
        if pt == "image-text-to-image" or bool(
            lower_tags & {"layout", "text-rendering"}
        ):
            score += 1
        if any(k in repo_name for k in ("turbo", "lightning", "schnell")):
            score -= 2
    elif task in {"t2v", "i2v", "multishot"}:
        if pt == "image-text-to-video" or "ti2v" in repo_name:
            score += 2
        elif task == "i2v" and (pt == "image-to-video" or "i2v" in repo_name):
            score += 1
        elif task == "t2v" and (pt == "text-to-video" or "t2v" in repo_name):
            score += 1
        if task == "multishot" and any(
            k in repo_name for k in ("i2v", "multishot", "multi-shot", "omni", "h3", "ltx-2.5")
        ):
            score += 1
        if any(k in lower_tags for k in ("text-to-audio-video", "image-to-audio-video")):
            score += 1
    elif task == "upscale":
        if any(k in repo_name for k in ("seedvr", "relayvsr", "upscal", "vsr", "super-res")):
            score += 3
        else:
            mismatch = True
            score -= 2
    elif task == "segment":
        if pt == "mask-generation" or "sam3" in repo_name or "segment" in repo_name:
            score += 3
        else:
            mismatch = True
            score -= 2
    elif task == "pose":
        if "sdpose" in repo_name or "pose" in repo_name:
            score += 3
        else:
            mismatch = True
            score -= 2
    elif task == "llm":
        is_base_only = bool(_BASE_ONLY_RE.search(repo_name)) and not any(
            k in repo_name for k in ("instruct", "chat", "coder")
        )
        if _LLM_TOY_OR_GUARD_RE.search(repo_name) or is_base_only:
            mismatch = True
            score -= 3
        else:
            score += 1
    elif task == "engineering":
        is_base_only = bool(_BASE_ONLY_RE.search(repo_name)) and not any(
            k in repo_name for k in ("instruct", "chat", "coder")
        )
        if _LLM_TOY_OR_GUARD_RE.search(repo_name) or is_base_only:
            mismatch = True
            score -= 3
        elif _ENGINEERING_RE.search(repo_name):
            score += 3
        else:
            score += 1
    elif task == "automation":
        is_base_only = bool(_BASE_ONLY_RE.search(repo_name)) and not any(
            k in repo_name for k in ("instruct", "chat", "agent", "vl")
        )
        if _LLM_TOY_OR_GUARD_RE.search(repo_name) or is_base_only:
            mismatch = True
            score -= 3
        elif _AUTOMATION_RE.search(repo_name) or pt == "image-text-to-text":
            score += 2
        else:
            score += 1
    elif task == "tts":
        if _BASE_ONLY_RE.search(repo_name) and not any(
            k in repo_name for k in ("voice", "instruct", "chat")
        ):
            mismatch = True
            score -= 2
        else:
            score += 1
    return (mismatch, score)


def release_month(timestamp: Any) -> tuple[int, int]:
    text = str(timestamp or "")
    if len(text) >= 7:
        try:
            return (int(text[:4]), int(text[5:7]))
        except ValueError:
            pass
    return (0, 0)


def _age_days(timestamp: Any) -> float:
    text = str(timestamp or "")
    if not text:
        return 365.0
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = (datetime.now(timezone.utc) - dt).total_seconds() / 86400.0
        return max(0.0, delta)
    except ValueError:
        return 365.0


def classify(item: dict[str, Any], pipeline: str) -> dict[str, Any]:
    card = item.get("cardData") if isinstance(item.get("cardData"), dict) else {}
    tags = _list_tags(item)
    tag_licenses = [
        s[8:] for s in tags if s.casefold().startswith("license:") and s[8:].strip()
    ]
    raw_license = card.get("license")
    if raw_license is None or raw_license == "" or raw_license == []:
        license_val: Any = (
            tag_licenses[0]
            if len(tag_licenses) == 1
            else tag_licenses
            if tag_licenses
            else "unknown"
        )
    else:
        license_val = raw_license
    ident = item["id"]
    org = ident.split("/")[0]
    repo_name = ident.split("/", 1)[-1].casefold()
    lib = str(item.get("library_name") or "").strip().casefold()
    base_models = base_models_for(item, card, tags)
    cross_org_base = any(
        "/" in b and b.split("/")[0].casefold() != org.casefold() for b in base_models
    )
    same_org_base = any(
        "/" in b and b.split("/")[0].casefold() == org.casefold() for b in base_models
    )
    quantized = is_quantized_repo(ident, card, tags, lib)
    is_repack = (cross_org_base and quantized) or (
        lib == "model optimizer" and not same_org_base
    )
    official = (org.casefold() in _PUBLISHER_IDS_CF) and not is_repack
    normalized = normalize_licenses(raw_license) | normalize_licenses(tag_licenses)
    license_name = str(card.get("license_name") or "").strip().casefold()
    license_link = str(card.get("license_link") or "").strip()
    gated_raw = item.get("gated", False)
    gated = is_gated(gated_raw)
    restricted = restriction_signal(normalized | {license_name})
    display_id = re.sub(r"\s+", "-", re.sub(r"\blicense\b", "", license_name)).strip(
        "-"
    )
    # Require a single unambiguous permissive license; conflicting permissive IDs stay unknown.
    known = (
        len(normalized) == 1
        and normalized <= PERMISSIVE_LICENSES
        and (not license_name or display_id in normalized)
        and (
            not license_link
            or license_link.casefold().startswith(STANDARD_LICENSE_URLS)
        )
    )
    raw_siblings = item.get("siblings")
    siblings = (
        [f for f in raw_siblings if isinstance(f, dict)]
        if isinstance(raw_siblings, list)
        else []
    )
    files = {
        f.get("rfilename") for f in siblings if isinstance(f.get("rfilename"), str)
    }
    license_file_listed = any(
        _LICENSE_FILE_RE.match(Path(f).name) for f in files if "/" not in f
    )
    weight_files = [f for f in files if f.endswith((".safetensors", ".gguf"))]
    weights = bool(weight_files)
    relation = str(card.get("base_model_relation") or "").strip().casefold()
    is_adapter = (
        "adapter_config.json" in files
        or lib == "peft"
        or relation == "adapter"
        or bool(re.search(r"(?:^|[-_])(?:ic[-_]?lora|lora)(?:$|[-_])", repo_name))
        or (
            bool(weight_files)
            and "model_index.json" not in files
            and all(
                "adapter" in f.casefold() or "lora" in f.casefold()
                for f in weight_files
            )
        )
    )
    card_listed = "README.md" in files
    alias = resolve_alias(ident)
    is_utility_name = bool(_UTILITY_RE.search(repo_name))
    # Accept packaged pipelines: model_index.json, official config.json repos (incl.
    # flux-3-image-klein / HunyuanImage-3.0-Instruct), and official single-file ComfyUI
    # distributions (LTX-2.5, LTX-2.3, FastH3, Bernini-R, Mage-Flow, SeedVR2, RelayVSR).
    if pipeline in MEDIA and pipeline != "image-text-to-image":
        has_manifest = (
            "model_index.json" in files
            or (
                "config.json" in files
                and lib not in {"peft", "model optimizer"}
                and (
                    lib not in {"", "unknown", "diffusers"}
                    or (official and weights and card_listed and not is_utility_name)
                )
            )
            or (
                official
                and weights
                and card_listed
                and not is_utility_name
                and (
                    lib == "diffusion-single-file"
                    or (alias is not None and ident.casefold() in {h.casefold() for h in (alias.get("hf_ids") or [])})
                )
            )
        )
    else:
        has_manifest = "config.json" in files or "model_index.json" in files

    license_class = (
        "restricted"
        if gated or restricted
        else "open-weight"
        if known and weights
        else "unknown"
    )
    if license_class == "restricted":
        rights_review = "restricted — manual legal/commercial review required"
    elif license_class == "open-weight":
        rights_review = (
            "permissive weight metadata listed — verify LICENSE file & commercial rights"
            if license_file_listed
            else "permissive weight metadata listed — no standalone LICENSE file at this revision; review required"
        )
    else:
        rights_review = "unknown — missing, conflicting, or unreviewed license terms"

    return dict(
        manifest_listed=has_manifest and not is_adapter,
        card_listed=card_listed,
        license_file_listed=license_file_listed,
        id=ident,
        tasks=tasks_for(item, pipeline),
        released=item.get("createdAt"),
        last_modified=item.get("lastModified"),
        date_basis="repository creation",
        license=license_val,
        license_name=license_name,
        gated=gated,
        license_class=license_class,
        code_license="unverified (inspect upstream code repo)",
        weights_access="gated" if gated else ("downloadable" if weights else "unlisted"),
        rights_review=rights_review,
        commercial="review required",
        resources=card.get("hardware", "unknown"),
        compatibility=item.get("library_name", "unknown"),
        revision=item.get("sha"),
        checkpoint_listed=weights,
        evidence="publisher" if official else "community",
        source="https://huggingface.co/" + ident,
        downloads=downloads(item.get("downloads")),
    )


def pipeline_for(item: dict[str, Any]) -> str | None:
    pt = item.get("pipeline_tag")
    tags = [t.casefold() for t in _list_tags(item)]
    repo_name = str(item.get("id") or "").split("/", 1)[-1].casefold()
    if not isinstance(pt, (str, type(None))):
        return None
    if pt in TASKS:
        return pt
    if pt == "any-to-any" and ("image-editing" in tags or "image-to-image" in tags):
        return "image-to-image"
    if pt == "unconditional-image-generation" and "relayvsr" in repo_name:
        return "video-to-video"
    if pt:
        return pt
    inferred = next((tag for tag in MEDIA if tag in tags), None)
    if inferred:
        return inferred
    if "image-editing" in tags:
        return "image-to-image"
    if any(k in repo_name for k in ("fasth3", "wan2.2-animate", "bernini")):
        return "image-to-video"
    if "mage-flow" in repo_name:
        return "image-to-image"
    if "seedvr" in repo_name or "relayvsr" in repo_name:
        return "video-to-video"
    if "sam3" in repo_name:
        return "mask-generation"
    if "sdpose" in repo_name:
        return "text-to-image"
    return None


def _hosted_modality_names(raw: Any) -> list[str]:
    names: list[str] = []
    if isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, str):
                names.append(entry.strip().casefold())
            elif isinstance(entry, dict) and isinstance(entry.get("type"), str):
                names.append(entry["type"].strip().casefold())
    return names


def _hosted_max_refs(item: dict[str, Any]) -> int:
    raw = item.get("input_modalities")
    if not isinstance(raw, list):
        return 0
    for entry in raw:
        if isinstance(entry, dict) and entry.get("type") == "image":
            refs = (entry.get("supported_inputs") or {}).get("references")
            if isinstance(refs, dict) and isinstance(refs.get("max"), int):
                return refs["max"]
            return 1
    return 0


def _iso_from_unix(value: Any) -> str | None:
    if isinstance(value, (int, float)) and value > 0:
        return datetime.fromtimestamp(value, tz=timezone.utc).isoformat()
    return None


def classify_hosted(
    item: dict[str, Any],
    task: str,
    source_key: str,
    pricing_join: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Classify one OpenRouter public catalog entry for a task, or return None if inapplicable."""
    if not isinstance(item, dict):
        return None
    if "siblings" in item or ("sha" in item and "created" not in item):
        return None
    ident = item.get("id")
    if not isinstance(ident, str) or "/" not in ident:
        return None
    if ident.startswith(("openrouter/", "~")) or ":" in ident:
        return None
    excluded, _ = is_excluded_model(ident, str(item.get("name") or ""))
    if excluded:
        return None
    has_or_shape = any(
        k in item
        for k in (
            "created",
            "canonical_slug",
            "architecture",
            "supported_parameters",
            "pricing_skus",
            "input_modalities",
        )
    )
    if not has_or_shape:
        return None

    provider, slug = ident.split("/", 1)
    slug_cf = slug.casefold()
    if _HOSTED_ROUTER_RE.search(slug_cf):
        return None
    arch = item.get("architecture") if isinstance(item.get("architecture"), dict) else {}
    in_mods = set(_hosted_modality_names(item.get("input_modalities"))) | set(
        _hosted_modality_names(arch.get("input_modalities"))
    )
    out_mods = set(_hosted_modality_names(item.get("output_modalities"))) | set(
        _hosted_modality_names(arch.get("output_modalities"))
    )
    req_in = set(_hosted_modality_names(item.get("required_input_modalities")))
    max_refs = _hosted_max_refs(item)
    frame_images = (
        item.get("supported_frame_images")
        if isinstance(item.get("supported_frame_images"), list)
        else []
    )
    if not frame_images and isinstance(item.get("input_modalities"), list):
        for entry in item["input_modalities"]:
            if isinstance(entry, dict) and entry.get("type") == "image":
                role_vals = ((entry.get("supported_inputs") or {}).get("role") or {}).get("values")
                if isinstance(role_vals, list):
                    frame_images = [str(v) for v in role_vals]

    params = item.get("supported_parameters")
    resolutions = item.get("supported_resolutions")
    transparent_bg = False
    if isinstance(params, dict):
        res_spec = params.get("resolution")
        if isinstance(res_spec, dict) and isinstance(res_spec.get("values"), list):
            resolutions = res_spec["values"]
        bg_spec = params.get("background")
        if isinstance(bg_spec, dict) and isinstance(bg_spec.get("values"), list):
            transparent_bg = "transparent" in bg_spec["values"]

    is_utility = bool(_HOSTED_UTILITY_RE.search(slug_cf))
    is_vector = "vector" in slug_cf or "svg" in slug_cf
    supports_edit = max_refs >= 1 or "image" in in_mods
    explicit_frame_list = "supported_frame_images" in item and isinstance(item.get("supported_frame_images"), list)
    supports_i2v = bool(frame_images) if explicit_frame_list else ("image" in in_mods)
    supports_t2v = ("video" not in req_in) and (
        "text" in in_mods or "text" in req_in or not in_mods
    )

    if source_key == "openrouter-images":
        if is_utility:
            return None
        if task == "edit" and not supports_edit:
            return None
        if task in {"photo", "anime"} and is_vector:
            return None
    elif source_key == "openrouter-videos":
        if task == "upscale":
            if "upscal" not in slug_cf:
                return None
        elif task == "video_edit":
            if "video-edit" not in slug_cf and "video" not in in_mods:
                return None
            if explicit_frame_list and not frame_images:
                return None
        else:
            if is_utility:
                return None
            if task == "t2v" and not supports_t2v:
                return None
            if task in {"i2v", "multishot"} and not supports_i2v:
                return None
    elif source_key == "openrouter-models":
        if task in {"llm", "engineering", "automation"}:
            if "text" not in out_mods or "image" in out_mods or "video" in out_mods:
                return None
        elif task == "tts":
            if "audio" not in out_mods or _HOSTED_MUSIC_RE.search(slug_cf):
                return None
        elif task == "stt":
            if "audio" not in in_mods or _HOSTED_MUSIC_RE.search(slug_cf):
                return None

    alias = resolve_alias(ident, str(item.get("name") or ""))
    is_open = item.get("is_open_weight") is True or bool(
        alias and alias.get("open_weight") is True
    )
    created_raw = item.get("created")
    released = _iso_from_unix(created_raw)

    pricing: dict[str, Any] = {}
    if isinstance(item.get("pricing"), dict) and item["pricing"]:
        pricing = dict(item["pricing"])
    elif isinstance(item.get("pricing_skus"), dict) and item["pricing_skus"]:
        pricing = dict(item["pricing_skus"])
    elif pricing_join and ident in pricing_join:
        pricing = dict(pricing_join[ident])

    caps: dict[str, Any]
    if source_key == "openrouter-images":
        caps = {
            "supports_edit": supports_edit,
            "max_references": max_refs,
            "resolutions": resolutions or [],
            "transparent_background": transparent_bg,
            "vector": is_vector,
        }
    elif source_key == "openrouter-videos":
        caps = {
            "supports_t2v": supports_t2v,
            "supports_i2v": supports_i2v,
            "resolutions": resolutions or [],
            "frame_images": frame_images,
            "generate_audio": bool(item.get("generate_audio")),
        }
    else:
        caps = {
            "input_modalities": sorted(in_mods),
            "output_modalities": sorted(out_mods),
            "context_length": item.get("context_length"),
        }

    fit = 0
    if task == "edit":
        if max_refs >= 8:
            fit += 2
        elif max_refs >= 1:
            fit += 1
        if "edit" in slug_cf:
            fit += 1
    elif task == "editorial":
        if is_vector or max_refs >= 4:
            fit += 1
    elif task == "product" and transparent_bg:
        fit += 2
    elif task in {"t2v", "i2v", "multishot"}:
        if item.get("generate_audio"):
            fit += 1
        if task in {"i2v", "multishot"} and len(frame_images) >= 2:
            fit += 2
    elif task == "stt" and _HOSTED_ASR_RE.search(slug_cf):
        fit += 3
    if item.get("benchmarks"):
        fit += 1

    row: dict[str, Any] = {
        "id": ident,
        "name": item.get("name") or ident,
        "provider": provider,
        "canonical_slug": item.get("canonical_slug"),
        "tasks": [task],
        "released": released,
        "date_basis": "openrouter catalog created timestamp",
        "deployment": "hosted-api",
        "license_class": "open-weight-hosted" if is_open else "proprietary",
        "commercial": "review provider ToS & spend budget",
        "privacy": "external API — never upload private/restricted IP",
        "capabilities": caps,
        "pricing": pricing,
        "evidence": "openrouter-catalog",
        "source": "https://openrouter.ai/" + ident,
        "_fit": fit,
        "_is_open": is_open,
        "_created_raw": int(created_raw) if isinstance(created_raw, (int, float)) else 0,
        "_has_or_bench": bool(item.get("benchmarks")),
    }
    if isinstance(item.get("benchmarks"), dict) and item["benchmarks"]:
        row["benchmarks"] = item["benchmarks"]
    return row


def classify_fal(item: dict[str, Any], task: str) -> dict[str, Any] | None:
    """Classify one fal.ai public catalog item for frontier ecosystems absent from OpenRouter."""
    if not isinstance(item, dict):
        return None
    if "siblings" in item or "sha" in item:
        return None
    if not (item.get("modelId") or item.get("shortDescription")):
        return None
    if item.get("deprecated") or item.get("removed"):
        return None
    ident = item.get("id")
    if not isinstance(ident, str) or "/" not in ident:
        return None
    title = str(item.get("title") or ident)
    excluded, _ = is_excluded_model(ident, title)
    if excluded:
        return None
    cat = str(item.get("category") or "").casefold()
    slug_cf = ident.casefold()
    if task != "upscale" and _HOSTED_UTILITY_RE.search(slug_cf):
        return None
    if task in {"t2v"} and cat != "text-to-video":
        return None
    if task in {"i2v", "multishot"} and cat not in {"image-to-video", "reference-to-video"}:
        return None
    if task == "edit" and cat not in {"image-to-image"} and "/edit" not in slug_cf:
        return None
    if task in {"photo", "editorial", "product"} and cat not in {"text-to-image"}:
        return None
    if task == "tts" and cat not in {"text-to-audio", "text-to-speech"}:
        return None
    if task == "stt" and cat not in {"speech-to-text"}:
        return None

    discovery = item.get("discovery") if isinstance(item.get("discovery"), dict) else {}
    provider = str(discovery.get("lab") or ident.split("/", 1)[0]).strip().casefold()
    # Normalize fal-ai wrapper prefix to actual lab
    if provider in {"fal-ai", "fal"}:
        parts = ident.split("/")
        provider = parts[1].casefold() if len(parts) > 1 else "fal"
    tags = [str(t).casefold() for t in (item.get("tags") or [])]
    dtags = [str(t).casefold() for t in (discovery.get("tags") or [])]
    all_tags = set(tags) | set(dtags)
    frame_images: list[str] = []
    if "first-last-frame" in all_tags or "capability:first-last-frame" in all_tags:
        frame_images = ["first_frame", "last_frame"]
    elif cat == "image-to-video":
        frame_images = ["first_frame"]

    alias = resolve_alias(ident, title)
    is_open = bool(alias and alias.get("open_weight") is True)
    pricing_text = str(item.get("pricingInfoOverride") or "").strip()
    pricing: dict[str, Any] = {"summary": pricing_text} if pricing_text else {}

    caps: dict[str, Any] = {
        "category": cat,
        "tags": sorted(t for t in tags if t)[:8],
    }
    if task in {"t2v", "i2v", "multishot"}:
        caps["frame_images"] = frame_images
        caps["supports_t2v"] = cat == "text-to-video"
        caps["supports_i2v"] = cat in {"image-to-video", "reference-to-video"}
    elif task in {"edit", "photo", "editorial", "product"}:
        caps["supports_edit"] = cat == "image-to-image" or "/edit" in slug_cf
        caps["vector"] = "vector" in slug_cf

    return {
        "id": "fal:" + ident,
        "name": title,
        "provider": provider,
        "canonical_slug": ident,
        "tasks": [task],
        "released": item.get("date") or item.get("publishedAt"),
        "date_basis": "fal.ai catalog date",
        "deployment": "hosted-api",
        "license_class": "open-weight-hosted" if is_open else "proprietary",
        "commercial": f"fal.ai licenseType={item.get('licenseType', 'review required')}; verify ToS & budget",
        "privacy": "external API — never upload private/restricted IP",
        "capabilities": caps,
        "pricing": pricing,
        "evidence": "fal-catalog",
        "source": "https://fal.ai/models/" + ident,
        "_fit": 2 if len(frame_images) >= 2 else 1,
        "_is_open": is_open,
        "_created_raw": 0,
        "_has_or_bench": False,
    }


def _parse_lmarena_rows(entries: list[Any]) -> dict[str, dict[str, Any]]:
    """Index LMArena HF dataset rows by normalized model_name -> best rating record."""
    out: dict[str, dict[str, Any]] = {}
    for row in entries:
        if not isinstance(row, dict) or "siblings" in row:
            continue
        name = row.get("model_name")
        rating = row.get("rating")
        if not isinstance(name, str) or not isinstance(rating, (int, float)):
            continue
        rec = {
            "model_name": name,
            "elo": float(rating),
            "rank": row.get("rank"),
            "ci_low": row.get("rating_lower"),
            "ci_high": row.get("rating_upper"),
            "category": row.get("category"),
            "license": row.get("license"),
            "published": row.get("leaderboard_publish_date"),
        }
        for key in (name.casefold(), _norm_key(name)):
            prev = out.get(key)
            if prev is None or rec["elo"] > prev["elo"]:
                out[key] = rec
    return out


def _parse_comfy_templates(entries: list[Any]) -> list[dict[str, Any]]:
    """Flatten Comfy-Org/workflow_templates index.json categories with pre-indexed search text."""
    templates: list[dict[str, Any]] = []
    for cat in entries:
        if not isinstance(cat, dict) or not isinstance(cat.get("templates"), list):
            continue
        for tmpl in cat["templates"]:
            if isinstance(tmpl, dict) and isinstance(tmpl.get("name"), str):
                name = tmpl["name"]
                models_txt = " ".join(str(m).casefold() for m in (tmpl.get("models") or []))
                hay = f"{name.casefold()} {models_txt} {str(tmpl.get('title') or '').casefold()}"
                templates.append({**tmpl, "_hay": hay})
    return templates


def _match_comfy_templates(
    ident: str, alias: dict[str, Any] | None, templates: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    if not templates:
        return []
    keywords: list[str] = []
    if alias:
        keywords.extend(
            str(k).casefold() for k in (alias.get("comfy_template_keywords") or []) if k
        )
    slug = ident.split("/", 1)[-1].casefold()
    norm_slug = re.sub(r"[-.]+", "_", slug)
    if len(norm_slug) >= 5:
        keywords.append(norm_slug)
    if not keywords:
        return []
    hits: list[dict[str, Any]] = []
    seen: set[str] = set()
    for tmpl in templates:
        name = str(tmpl.get("name") or "")
        if name in seen:
            continue
        hay = tmpl.get("_hay")
        if not isinstance(hay, str):
            hay = (
                name.casefold()
                + " "
                + " ".join(str(m).casefold() for m in (tmpl.get("models") or []))
                + " "
                + str(tmpl.get("title") or "").casefold()
            )
        for kw in keywords:
            if kw in hay:
                seen.add(name)
                hits.append(
                    {
                        "name": name,
                        "title": tmpl.get("title"),
                        "usage": tmpl.get("usage") or 0,
                        "open_source": tmpl.get("openSource"),
                        "min_comfyui_version": tmpl.get("minComfyUIVersion"),
                        "tutorial_url": tmpl.get("tutorialUrl"),
                    }
                )
                break
    hits.sort(key=lambda h: int(h.get("usage") or 0), reverse=True)
    return hits[:3]


def _lookup_benchmark_scores(
    ident: str,
    name: str,
    task: str,
    alias: dict[str, Any] | None,
    lmarena_map: dict[str, dict[str, Any]],
    snapshot: dict[str, Any],
) -> dict[str, Any]:
    """Resolve live LMArena Elo + dated AA snapshot Elo + AA pricing for a candidate."""
    lm_hit: dict[str, Any] | None = None
    candidates_to_try: list[str] = [ident, name]
    if "/" in ident:
        candidates_to_try.append(ident.split("/", 1)[-1])
    if alias:
        candidates_to_try.extend(str(x) for x in (alias.get("lmarena_names") or []))
        candidates_to_try.extend(str(x) for x in (alias.get("aa_names") or []))

    for key in candidates_to_try:
        if not key:
            continue
        hit = lmarena_map.get(key.casefold()) or lmarena_map.get(_norm_key(key))
        if hit is not None:
            lm_hit = hit
            break

    aa_section_key = (
        "edit"
        if task == "edit"
        else "t2v"
        if task == "t2v"
        else "i2v"
        if task in {"i2v", "multishot"}
        else "t2i"
        if task in {"anime", "editorial", "photo", "product"}
        else None
    )
    aa_hit: dict[str, Any] | None = None
    if aa_section_key:
        aa_table = (snapshot.get("aa_elo") or {}).get(aa_section_key) or {}
        aa_norm = {_norm_key(k): (k, v) for k, v in aa_table.items() if isinstance(v, dict)}
        for key in candidates_to_try:
            if not key:
                continue
            found = aa_norm.get(_norm_key(key))
            if found is not None:
                aa_hit = {"name": found[0], **found[1]}
                break

    out: dict[str, Any] = {}
    if lm_hit:
        out["lmarena"] = lm_hit
    if aa_hit:
        out["artificial_analysis"] = aa_hit
    return out


def _vram_receipt_for(
    ident: str, alias: dict[str, Any] | None, snapshot: dict[str, Any]
) -> dict[str, Any]:
    vram_cfg = snapshot.get("rtx5090_vram_receipts") or {}
    measured = vram_cfg.get("measured") or {}
    keys_to_try = [ident]
    if alias and alias.get("canonical_id"):
        keys_to_try.append(str(alias["canonical_id"]))
    for key in keys_to_try:
        if key in measured and isinstance(measured[key], dict):
            return dict(measured[key])
    return {
        "vram_status": str(vram_cfg.get("default_unmeasured_status") or "unmeasured"),
        "peak_vram_gib": None,
    }


def _normalize_elo(elo: float, low: float, high: float) -> float:
    if high <= low:
        return 50.0
    pct = (elo - low) / (high - low)
    return round(max(10.0, min(100.0, 15.0 + pct * 85.0)), 2)


def _weights_for(deployment: str, optimize: str) -> dict[str, float]:
    if deployment == "open":
        if optimize == "quality":
            return {
                "quality_benchmark": 0.52,
                "task_fitness": 0.20,
                "local_readiness_rtx5090": 0.10,
                "recency": 0.06,
                "license_commercial": 0.08,
                "speed_cost_efficiency": 0.02,
                "documentation_reproducibility": 0.02,
            }
        if optimize in {"speed", "cost"}:
            return {
                "quality_benchmark": 0.26,
                "task_fitness": 0.20,
                "local_readiness_rtx5090": 0.16,
                "recency": 0.06,
                "license_commercial": 0.08,
                "speed_cost_efficiency": 0.22,
                "documentation_reproducibility": 0.02,
            }
        return {
            "quality_benchmark": 0.38,
            "task_fitness": 0.22,
            "local_readiness_rtx5090": 0.14,
            "recency": 0.10,
            "license_commercial": 0.10,
            "speed_cost_efficiency": 0.04,
            "documentation_reproducibility": 0.02,
        }
    # Hosted / closed-source weights
    if optimize == "quality":
        return {
            "quality_benchmark": 0.60,
            "task_fitness": 0.20,
            "recency": 0.08,
            "license_commercial": 0.04,
            "speed_cost_efficiency": 0.04,
            "documentation_reproducibility": 0.04,
        }
    if optimize in {"speed", "cost"}:
        return {
            "quality_benchmark": 0.30,
            "task_fitness": 0.22,
            "recency": 0.08,
            "license_commercial": 0.04,
            "speed_cost_efficiency": 0.32,
            "documentation_reproducibility": 0.04,
        }
    return {
        "quality_benchmark": 0.44,
        "task_fitness": 0.24,
        "recency": 0.12,
        "license_commercial": 0.04,
        "speed_cost_efficiency": 0.12,
        "documentation_reproducibility": 0.04,
    }


def _score_open_candidate(
    row: dict[str, Any],
    mismatch: bool,
    raw_fit: int,
    benchmarks: dict[str, Any],
    installed: bool,
    comfy_templates: list[dict[str, Any]],
    vram_receipt: dict[str, Any],
    prompt_guide_id: str | None,
    optimize: str,
) -> tuple[float, dict[str, float]]:
    # 1. Quality / benchmark axis (capped <=45 when unbenchmarked)
    lm = benchmarks.get("lmarena")
    aa = benchmarks.get("artificial_analysis")
    if lm and aa:
        lm_n = _normalize_elo(lm["elo"], 950.0, 1550.0)
        aa_n = _normalize_elo(aa["elo"], 800.0, 1270.0)
        q_score = min(100.0, 0.65 * max(lm_n, aa_n) + 0.35 * min(lm_n, aa_n) + 1.5)
    elif lm:
        q_score = _normalize_elo(lm["elo"], 950.0, 1550.0)
    elif aa:
        q_score = _normalize_elo(aa["elo"], 800.0, 1270.0)
    else:
        dl = downloads(row.get("downloads"))
        dl_bonus = min(8.0, math.log10(dl + 1.0) * 1.1)
        pub_bonus = 5.0 if row.get("evidence") == "publisher" else 0.0
        q_score = min(45.0, 26.0 + dl_bonus + pub_bonus)

    # 2. Task fitness axis
    fit_score = max(0.0, min(100.0, 50.0 + raw_fit * 12.0))
    if mismatch:
        fit_score = max(0.0, fit_score - 45.0)
    repo_name = row["id"].split("/", 1)[-1].casefold()
    if optimize in {"speed", "cost"} and _FAST_VARIANT_RE.search(repo_name):
        fit_score = min(100.0, fit_score + 12.0)

    # 3. Local readiness on solapsvs RTX 5090
    local_score = 0.0
    if installed:
        local_score += 40.0
    if comfy_templates:
        local_score += 30.0
    vram_status = vram_receipt.get("vram_status")
    if vram_status == "measured_fits":
        local_score += 30.0
    elif vram_status == "unmeasured":
        local_score += 10.0

    # 4. Recency axis (smooth exponential decay)
    recency_score = round(100.0 * math.exp(-_age_days(row.get("released")) / 270.0), 2)

    # 5. License / commercial axis
    lic_class = row.get("license_class")
    if lic_class == "open-weight":
        lic_score = 100.0
    elif lic_class == "restricted":
        lic_score = 40.0 if row.get("gated") else 60.0
    else:
        lic_score = 25.0

    # 6. Speed / cost efficiency (local open weights = $0 marginal API cost)
    speed_score = 72.0
    if _FAST_VARIANT_RE.search(repo_name) or any(
        k in repo_name for k in ("4b", "5b", "small", "klein")
    ):
        speed_score = 92.0

    # 7. Documentation / reproducibility
    doc_score = 40.0
    if row.get("card_listed"):
        doc_score += 25.0
    if row.get("license_file_listed"):
        doc_score += 15.0
    if prompt_guide_id:
        doc_score += 20.0

    breakdown = {
        "quality_benchmark": round(q_score, 2),
        "task_fitness": round(fit_score, 2),
        "local_readiness_rtx5090": round(local_score, 2),
        "recency": round(recency_score, 2),
        "license_commercial": round(lic_score, 2),
        "speed_cost_efficiency": round(speed_score, 2),
        "documentation_reproducibility": round(doc_score, 2),
    }
    weights = _weights_for("open", optimize)
    total = sum(breakdown[k] * w for k, w in weights.items())
    if mismatch:
        total -= 25.0
    if row.get("evidence") != "publisher":
        total -= 6.0
    return round(total, 2), breakdown


def _estimate_hosted_cost_score(
    hrow: dict[str, Any], benchmarks: dict[str, Any]
) -> float:
    aa = benchmarks.get("artificial_analysis") or {}
    if isinstance(aa.get("price_per_1k_images_usd"), (int, float)):
        p1k = float(aa["price_per_1k_images_usd"])
        if p1k >= 150.0:
            return 20.0
        if p1k >= 75.0:
            return 45.0
        if p1k >= 30.0:
            return 70.0
        return 90.0
    if isinstance(aa.get("price_per_min_usd"), (int, float)):
        pmin = float(aa["price_per_min_usd"])
        if pmin >= 30.0:
            return 25.0
        if pmin >= 14.0:
            return 55.0
        if pmin >= 7.0:
            return 75.0
        return 92.0
    pricing = hrow.get("pricing") or {}
    if isinstance(pricing, dict) and pricing:
        if "image_output" in pricing:
            return 65.0
        return 60.0
    return 48.0


def _score_hosted_candidate(
    hrow: dict[str, Any],
    benchmarks: dict[str, Any],
    prompt_guide_id: str | None,
    optimize: str,
) -> tuple[float, dict[str, float]]:
    lm = benchmarks.get("lmarena")
    aa = benchmarks.get("artificial_analysis")
    if lm and aa:
        lm_n = _normalize_elo(lm["elo"], 1000.0, 1620.0)
        aa_n = _normalize_elo(aa["elo"], 850.0, 1280.0)
        q_score = min(100.0, 0.65 * max(lm_n, aa_n) + 0.35 * min(lm_n, aa_n) + 1.5)
    elif lm:
        q_score = _normalize_elo(lm["elo"], 1000.0, 1620.0)
    elif aa:
        q_score = _normalize_elo(aa["elo"], 850.0, 1280.0)
    else:
        q_score = 52.0 if hrow.get("_has_or_bench") else 42.0

    slug_cf = hrow["id"].split("/", 1)[-1].casefold()
    is_fast = bool(_FAST_VARIANT_RE.search(slug_cf))
    raw_fit = int(hrow.get("_fit") or 0)
    fit_score = max(0.0, min(100.0, 52.0 + raw_fit * 12.0))
    if is_fast:
        if optimize in {"speed", "cost"}:
            fit_score = min(100.0, fit_score + 14.0)
        else:
            fit_score = max(0.0, fit_score - 14.0)

    recency_score = round(100.0 * math.exp(-_age_days(hrow.get("released")) / 240.0), 2)
    lic_score = 75.0 if hrow.get("license_class") == "open-weight-hosted" else 60.0
    cost_score = _estimate_hosted_cost_score(hrow, benchmarks)
    if is_fast:
        cost_score = min(100.0, cost_score + 18.0)

    doc_score = 50.0
    if hrow.get("pricing"):
        doc_score += 25.0
    if prompt_guide_id:
        doc_score += 25.0

    breakdown = {
        "quality_benchmark": round(q_score, 2),
        "task_fitness": round(fit_score, 2),
        "recency": round(recency_score, 2),
        "license_commercial": round(lic_score, 2),
        "speed_cost_efficiency": round(cost_score, 2),
        "documentation_reproducibility": round(doc_score, 2),
    }
    weights = _weights_for("hosted", optimize)
    total = sum(breakdown[k] * w for k, w in weights.items())
    return round(total, 2), breakdown


def _select_techniques(
    task: str,
    matched_families: set[str],
    comfy_templates: list[dict[str, Any]],
    *,
    compact: bool = False,
    privacy: str = "public",
) -> list[dict[str, Any]]:
    registry = load_techniques_registry()
    entries = registry.get("techniques")
    if not isinstance(entries, list) or not entries:
        return [
            {
                "id": f"fallback-{task}-{idx}",
                "title": text,
                "tasks": [task],
                "applicable_families": [],
                "primary_sources": [],
                "verified_at": None,
            }
            for idx, text in enumerate(TECHNIQUES_BY_TASK.get(task, ()), 1)
        ]

    selected: list[tuple[int, dict[str, Any]]] = []
    for tech in entries:
        if not isinstance(tech, dict):
            continue
        if task not in (tech.get("tasks") or []):
            continue
        fams = {str(f).casefold() for f in (tech.get("applicable_families") or [])}
        overlap = len(fams & matched_families)
        if compact:
            summary = (
                (tech.get("short_summary_private") if privacy == "private" else None)
                or tech.get("short_summary")
                or tech.get("when_to_use")
                or ""
            )
            item = {
                "id": tech.get("id"),
                "title": tech.get("title"),
                "summary": summary,
            }
        else:
            tags = [str(t).casefold() for t in (tech.get("comfy_template_tags") or [])]
            linked_wf: list[str] = []
            if comfy_templates and tags:
                for tmpl in comfy_templates:
                    tname = str(tmpl.get("name") or "")
                    if any(tag in tname.casefold() for tag in tags):
                        linked_wf.append(tname)
                    if len(linked_wf) >= 4:
                        break
            item = dict(tech)
            if linked_wf:
                item["matched_comfy_templates"] = linked_wf
        selected.append((overlap, item))
    selected.sort(key=lambda pair: pair[0], reverse=True)
    if selected:
        return [item for _, item in (selected[:4] if compact else selected)]
    return [
        {
            "id": f"fallback-{task}-{idx}",
            "title": text,
            "tasks": [task],
            "applicable_families": [],
            "primary_sources": [],
            "verified_at": registry.get("verified_at"),
        }
        for idx, text in enumerate(TECHNIQUES_BY_TASK.get(task, ()), 1)
    ]


def _select_with_org_diversity(
    rows: list[dict[str, Any]],
    scores_meta: dict[str, tuple[bool, int]],
    *,
    max_per_org: int = 2,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Allow up to 2 per org ONLY when distinct positive-fit tier; dedupe mirror slugs."""
    picked: list[dict[str, Any]] = []
    org_items: dict[str, list[dict[str, Any]]] = {}
    seen_slugs: set[str] = set()
    for row in rows:
        org = row["id"].split("/")[0].casefold()
        slug = _norm_key(row["id"].split("/", 1)[-1])
        # Deduplicate mirror repos (e.g., Comfy-Org/Bernini-R vs ByteDance/Bernini-R)
        if slug and slug in seen_slugs:
            continue
        prior = org_items.get(org, [])
        if not prior:
            picked.append(row)
            org_items[org] = [row]
            if slug:
                seen_slugs.add(slug)
        elif len(prior) < max_per_org:
            mismatch, raw_fit = scores_meta.get(row["id"], (False, 0))
            repo_name = row["id"].split("/", 1)[-1].casefold()
            if (
                not mismatch
                and raw_fit >= 0
                and not _DEV_VARIANT_RE.search(repo_name)
                and not _BASE_ONLY_RE.search(repo_name)
            ):
                first = prior[0]
                distinct_license = row.get("license_class") != first.get("license_class")
                distinct_speed = bool(_FAST_VARIANT_RE.search(repo_name)) != bool(
                    _FAST_VARIANT_RE.search(first["id"].split("/", 1)[-1].casefold())
                )
                distinct_size = ("5b" in repo_name) != ("5b" in first["id"].casefold()) or (
                    "4b" in repo_name and "9b" in first["id"].casefold()
                )
                if distinct_license or distinct_speed or distinct_size:
                    picked.append(row)
                    prior.append(row)
                    if slug:
                        seen_slugs.add(slug)
        if len(picked) >= limit:
            break
    return picked


def _select_hosted_with_provider_diversity(
    rows: list[dict[str, Any]], *, max_per_provider: int = 2, limit: int = 8
) -> list[dict[str, Any]]:
    """Deduplicate canonical models across OpenRouter/fal and normalize provider names."""
    picked: list[dict[str, Any]] = []
    prov_items: dict[str, list[dict[str, Any]]] = {}
    canonical_picked: dict[str, dict[str, Any]] = {}
    for row in rows:
        prov = _norm_key(str(row.get("provider") or ""))
        canon = row.get("_canonical_id")
        slug_new = row["id"].split("/", 1)[-1].casefold()
        is_fast_new = bool(_FAST_VARIANT_RE.search(slug_new))
        # Deduplicate same canonical model + speed tier across OpenRouter & fal.ai,
        # merging pricing onto the primary entry if it lacked pricing.
        canon_key = f"{canon}:{'fast' if is_fast_new else 'flagship'}" if canon else None
        if canon_key and canon_key in canonical_picked:
            existing = canonical_picked[canon_key]
            if not existing.get("pricing") and row.get("pricing"):
                existing["pricing"] = dict(row["pricing"])
            continue
        prior = prov_items.get(prov, [])
        if not prior:
            picked.append(row)
            prov_items[prov] = [row]
            if canon_key:
                canonical_picked[canon_key] = row
        elif len(prior) < max_per_provider:
            slug_old = prior[0]["id"].split("/", 1)[-1].casefold()
            if is_fast_new != bool(_FAST_VARIANT_RE.search(slug_old)):
                picked.append(row)
                prior.append(row)
                if canon_key:
                    canonical_picked[canon_key] = row
        if len(picked) >= limit:
            break
    return picked


def _clean_candidate(
    row: dict[str, Any], *, explain: bool, compact: bool
) -> dict[str, Any]:
    out = {k: v for k, v in row.items() if not k.startswith("_")}
    if not explain:
        out.pop("score_breakdown", None)
    if compact:
        for drop_key in (
            "code_license",
            "date_basis",
            "resources",
            "commercial",
            "canonical_slug",
            "rights_review",
            "weights_access",
            "compatibility",
            "card",
            "source",
            "observed",
            "manifest_listed",
            "checkpoint_listed",
            "card_listed",
            "license_file_listed",
            "downloads",
            "last_modified",
            "evidence",
            "privacy",
            "tasks",
        ):
            out.pop(drop_key, None)
        if isinstance(out.get("comfy_templates"), list):
            out["comfy_templates"] = [
                t["name"] if isinstance(t, dict) and t.get("name") else t
                for t in out["comfy_templates"][:2]
            ]
        vram = out.get("vram_receipt")
        if isinstance(vram, dict) and vram.get("vram_status") == "unmeasured":
            out["vram_receipt"] = "unmeasured"
        bench = out.get("benchmarks")
        if isinstance(bench, dict):
            compact_bench: dict[str, Any] = {}
            for bkey in ("lmarena", "artificial_analysis"):
                bval = bench.get(bkey)
                if isinstance(bval, dict) and bval.get("elo") is not None:
                    compact_bench[bkey] = {
                        "elo": round(float(bval["elo"]), 1),
                        "rank": bval.get("rank"),
                    }
            if compact_bench:
                out["benchmarks"] = compact_bench
            else:
                out.pop("benchmarks", None)
    return out


def _direct_only_for_task(
    task: str, privacy: str, snapshot: dict[str, Any]
) -> list[dict[str, Any]]:
    if privacy == "private":
        return []
    out: list[dict[str, Any]] = []
    for entry in snapshot.get("direct_only_models") or []:
        if not isinstance(entry, dict):
            continue
        if task in (entry.get("tasks") or []):
            out.append(dict(entry))
    return out


def task_research(
    task: str,
    *,
    privacy: str = "public",
    license_filter: str = "all",
    optimize: str = "balanced",
    inventory_path: Path | None = None,
    top_open: int = 5,
    top_closed: int = 8,
    compact: bool = False,
    explain: bool = False,
) -> dict[str, Any]:
    """Query public metadata only (HF + LMArena + ComfyUI + OpenRouter + fal.ai). Never send prompts."""
    pipeline = RESEARCH[task]
    params = {
        "pipeline_tag": pipeline,
        "sort": "createdAt",
        "direction": -1,
        "limit": 30,
        "full": "true",
        "cardData": "true",
    }
    base = "https://huggingface.co/api/models?"
    urls: dict[str, str] = {
        tag: base + urlencode({**params, "pipeline_tag": tag, "sort": "trendingScore"})
        for tag, tasks in TASKS.items()
        if task in tasks
    }
    if "image-text-to-image" in urls:
        urls["HiDream-ai"] = base + urlencode(
            {**params, "author": "HiDream-ai", "pipeline_tag": "image-text-to-image"}
        )
    if task == "edit":
        urls["image-editing"] = base + urlencode(
            {
                k: v
                for k, v in {
                    **params,
                    "filter": "image-editing",
                    "sort": "trendingScore",
                }.items()
                if k != "pipeline_tag"
            }
        )
        urls["Qwen-t2i-edit"] = base + urlencode(
            {
                **params,
                "author": "Qwen",
                "pipeline_tag": "text-to-image",
                "filter": "image-editing",
            }
        )
        urls["MiniMaxAI-edit"] = base + urlencode(
            {
                **params,
                "author": "MiniMaxAI",
                "pipeline_tag": "text-to-image",
                "filter": "image-editing",
            }
        )
    if task == "anime":
        urls["anime"] = base + urlencode(
            {
                **params,
                "pipeline_tag": "text-to-image",
                "filter": "anime",
                "sort": "trendingScore",
            }
        )
    if task in {"t2v", "i2v", "multishot"}:
        urls["MiniMaxAI-video"] = base + urlencode(
            {**params, "author": "MiniMaxAI", "pipeline_tag": "image-text-to-video"}
        )
        # SPECIALISTS["text-to-video"] already queries Lightricks & Wan-AI on t2v; avoid duplicate URLs.
        if pipeline != "text-to-video":
            urls["Lightricks-t2v"] = base + urlencode(
                {**params, "author": "Lightricks", "pipeline_tag": "text-to-video"}
            )
            urls["Wan-AI-t2v"] = base + urlencode(
                {**params, "author": "Wan-AI", "pipeline_tag": "text-to-video"}
            )
    if task == "upscale":
        urls["upscale-search"] = base + urlencode(
            {"search": "SeedVR2", "sort": "downloads", "direction": -1, "limit": 10, "full": "true", "cardData": "true"}
        )
        urls["relayvsr-search"] = base + urlencode(
            {"search": "RelayVSR", "sort": "downloads", "direction": -1, "limit": 10, "full": "true", "cardData": "true"}
        )
    if task == "pose":
        urls["pose-search"] = base + urlencode(
            {"search": "SDPose", "sort": "downloads", "direction": -1, "limit": 10, "full": "true", "cardData": "true"}
        )
    if task == "engineering":
        urls["coding-trending"] = base + urlencode(
            {
                **params,
                "pipeline_tag": "text-generation",
                "search": "coder",
                "sort": "trendingScore",
            }
        )
        for author, kw in (
            ("Qwen", "Coder"),
            ("mistralai", "Devstral"),
            ("deepseek-ai", "Coder"),
        ):
            urls[f"{author}-{kw.lower()}"] = base + urlencode(
                {**params, "author": author, "search": kw}
            )
    if task == "automation":
        urls["agent-trending"] = base + urlencode(
            {
                **params,
                "pipeline_tag": "text-generation",
                "search": "agent",
                "sort": "trendingScore",
            }
        )
        urls["gui-vlm-trending"] = base + urlencode(
            {
                **params,
                "pipeline_tag": "image-text-to-text",
                "sort": "trendingScore",
            }
        )
        for author in ("Qwen", "zai-org", "ByteDance"):
            urls[f"{author}-vlm"] = base + urlencode(
                {**params, "author": author, "pipeline_tag": "image-text-to-text"}
            )

    for name in SPECIALISTS.get(pipeline, ()):
        urls[name] = base + urlencode({**params, "author": name})

    # Live LMArena zero-auth HF Datasets Server
    lm_spec = LMARENA_TASK_CONFIGS.get(task)
    if lm_spec is not None:
        cfg, cat = lm_spec
        if cat:
            q = urlencode(
                {
                    "dataset": "lmarena-ai/leaderboard-dataset",
                    "config": cfg,
                    "split": "latest",
                    "where": f"\"category\"='{cat}'",
                    "offset": 0,
                    "length": 100,
                }
            )
            urls[f"lmarena-{cfg}-{cat}"] = (
                "https://datasets-server.huggingface.co/filter?" + q
            )
        else:
            q = urlencode(
                {
                    "dataset": "lmarena-ai/leaderboard-dataset",
                    "config": cfg,
                    "split": "latest",
                    "offset": 0,
                    "length": 100,
                }
            )
            urls[f"lmarena-{cfg}"] = (
                "https://datasets-server.huggingface.co/rows?" + q
            )

    # Live ComfyUI official workflow templates (media tasks)
    if task in {
        "edit",
        "anime",
        "editorial",
        "photo",
        "product",
        "t2v",
        "i2v",
        "multishot",
        "video_edit",
        "upscale",
        "segment",
        "pose",
    }:
        urls["comfy-workflows"] = COMFY_WORKFLOW_TEMPLATES_URL

    # Hosted catalogs (skipped entirely when privacy == "private")
    if privacy != "private":
        hosted_source = HOSTED_TASK_SOURCES.get(task)
        if hosted_source is not None:
            urls[hosted_source[0]] = hosted_source[1]
            # Join OpenRouter /api/v1/models pricing onto image models
            if hosted_source[0] == "openrouter-images":
                urls["openrouter-models-pricing"] = "https://openrouter.ai/api/v1/models"
        for fal_key, fal_url in FAL_TASK_URLS.get(task, ()):
            urls[fal_key] = fal_url

    # Deduplicate identical URLs and schedule slower hosts first to minimize tail latency.
    dedup_urls: dict[str, str] = {}
    seen_urls: set[str] = set()
    for name, u in urls.items():
        if u not in seen_urls:
            seen_urls.add(u)
            dedup_urls[name] = u
    urls = dedup_urls

    def _host_priority(name: str) -> int:
        h = (urlparse(urls[name]).hostname or "").casefold()
        if "fal.ai" in h:
            return 0
        if "openrouter.ai" in h:
            return 1
        if "datasets-server" in h:
            return 2
        if "raw.githubusercontent.com" in h:
            return 3
        return 4

    ordered_names = sorted(urls.keys(), key=_host_priority)
    errors: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=16) as pool:
        fetched_list = list(pool.map(lambda name: fetch(name, urls, errors), ordered_names))
    feeds = dict(zip(ordered_names, fetched_list))

    snapshot = load_benchmarks_snapshot()
    snap_status = snapshot_staleness_status(snapshot)
    inv_tokens, inv_status = load_solapsvs_inventory(inventory_path)

    lmarena_entries: list[Any] = []
    comfy_templates: list[dict[str, Any]] = []
    or_pricing_join: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []

    # First pass: collect enrichment feeds (LMArena, ComfyUI templates, OpenRouter pricing)
    for source, entries in feeds.items():
        if not entries:
            reason = errors.get(source)
            if reason == "no matches":
                warnings.append(f"{source} returned no matches")
            elif reason:
                warnings.append(f"{source} failed ({reason})")
            else:
                warnings.append(f"{source} unavailable or no matches")
            continue
        if source.startswith("lmarena-"):
            lmarena_entries.extend(entries)
        elif source == "comfy-workflows":
            comfy_templates = _parse_comfy_templates(entries)
        elif source == "openrouter-models-pricing":
            for m in entries:
                if (
                    isinstance(m, dict)
                    and isinstance(m.get("id"), str)
                    and isinstance(m.get("pricing"), dict)
                    and m["pricing"]
                ):
                    or_pricing_join[m["id"]] = m["pricing"]

    lmarena_map = _parse_lmarena_rows(lmarena_entries)

    leads: dict[str, dict[str, Any]] = {}
    scores_meta: dict[str, tuple[bool, int]] = {}
    hosted_leads: dict[str, dict[str, Any]] = {}
    excluded_hits: list[str] = []

    for source, entries in feeds.items():
        if not entries:
            continue
        if source.startswith("lmarena-") or source in {
            "comfy-workflows",
            "openrouter-models-pricing",
        }:
            continue
        if source.startswith("openrouter-"):
            for item in entries:
                try:
                    hrow = classify_hosted(item, task, source, pricing_join=or_pricing_join)
                    if hrow is not None:
                        hosted_leads[hrow["id"]] = hrow
                except (AttributeError, KeyError, TypeError, ValueError):
                    warnings.append(f"{source} invalid entry")
            continue
        if source.startswith("fal-"):
            for item in entries:
                try:
                    frow = classify_fal(item, task)
                    if frow is not None:
                        hosted_leads[frow["id"]] = frow
                except (AttributeError, KeyError, TypeError, ValueError):
                    warnings.append(f"{source} invalid entry")
            continue
        for item in entries:
            try:
                if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                    continue
                ident_raw = item["id"]
                excluded, _ = is_excluded_model(ident_raw)
                if excluded:
                    excluded_hits.append(ident_raw)
                    continue
                tag = pipeline_for(item)
                if tag not in TASKS:
                    continue
                row = classify(item, tag)
                if task not in row["tasks"]:
                    continue
                ident = row["id"]
                if (
                    not re.fullmatch(
                        r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*", ident
                    )
                    or not re.fullmatch(r"[a-f0-9]{40}", row["revision"] or "")
                    or not row["manifest_listed"]
                    or not row["checkpoint_listed"]
                ):
                    continue
                row["card"] = (
                    row["source"] + "/blob/" + row["revision"] + "/README.md"
                    if row["card_listed"]
                    else None
                )
                leads[ident] = row
                scores_meta[ident] = task_fit_score(item, row, task)
            except (AttributeError, KeyError, TypeError):
                warnings.append(f"{source} invalid entry")

    # Score & enrich open candidates
    matched_families: set[str] = set()
    inv_matched = 0
    for ident, row in leads.items():
        alias = resolve_alias(ident)
        if alias and alias.get("family"):
            matched_families.add(str(alias["family"]).casefold())
        installed = is_installed_on_solapsvs(ident, alias, inv_tokens)
        if installed:
            inv_matched += 1
        c_tmpls = _match_comfy_templates(ident, alias, comfy_templates)
        vram = _vram_receipt_for(ident, alias, snapshot)
        bench = _lookup_benchmark_scores(ident, ident, task, alias, lmarena_map, snapshot)
        pguide = alias.get("prompt_guide_id") if alias else None
        mismatch, raw_fit = scores_meta[ident]
        total, breakdown = _score_open_candidate(
            row,
            mismatch,
            raw_fit,
            bench,
            installed,
            c_tmpls,
            vram,
            pguide,
            optimize,
        )
        row["installed_on_solapsvs"] = installed
        row["vram_receipt"] = vram
        if c_tmpls:
            row["comfy_templates"] = c_tmpls
        if bench:
            row["benchmarks"] = bench
        if pguide:
            row["prompt_guide_id"] = pguide
        row["score"] = total
        row["score_breakdown"] = breakdown
        row["_sort_key"] = (
            total,
            not mismatch,
            row["evidence"] == "publisher",
            downloads(row.get("downloads")),
            str(row.get("last_modified") or row.get("released") or ""),
        )

    open_sorted = sorted(leads.values(), key=lambda r: r["_sort_key"], reverse=True)
    if license_filter == "permissive":
        open_commercial_pool = [r for r in open_sorted if r["license_class"] == "open-weight"]
        open_restricted_pool: list[dict[str, Any]] = []
        merged_pool = open_commercial_pool
    else:
        open_commercial_pool = [r for r in open_sorted if r["license_class"] == "open-weight"]
        open_restricted_pool = [r for r in open_sorted if r["license_class"] != "open-weight"]
        merged_pool = open_sorted

    open_commercial = _select_with_org_diversity(
        open_commercial_pool, scores_meta, max_per_org=2, limit=top_open
    )
    open_restricted = _select_with_org_diversity(
        open_restricted_pool, scores_meta, max_per_org=2, limit=top_open
    )
    merged_open = _select_with_org_diversity(
        merged_pool, scores_meta, max_per_org=2, limit=top_open
    )

    # Score & enrich hosted candidates (empty when privacy == "private")
    if privacy == "private":
        hosted_selected: list[dict[str, Any]] = []
    else:
        for hid, hrow in hosted_leads.items():
            alias = resolve_alias(hid.removeprefix("fal:"), str(hrow.get("name") or ""))
            if alias and alias.get("family"):
                matched_families.add(str(alias["family"]).casefold())
            bench = _lookup_benchmark_scores(
                hid.removeprefix("fal:"),
                str(hrow.get("name") or ""),
                task,
                alias,
                lmarena_map,
                snapshot,
            )
            pguide = alias.get("prompt_guide_id") if alias else None
            total, breakdown = _score_hosted_candidate(hrow, bench, pguide, optimize)
            if alias and alias.get("canonical_id"):
                hrow["_canonical_id"] = str(alias["canonical_id"])
            if bench:
                existing_bench = hrow.get("benchmarks")
                if isinstance(existing_bench, dict):
                    hrow["benchmarks"] = {**existing_bench, **bench}
                else:
                    hrow["benchmarks"] = bench
            if pguide:
                hrow["prompt_guide_id"] = pguide
            hrow["score"] = total
            hrow["score_breakdown"] = breakdown
            hrow["_sort_key"] = (
                total,
                not bool(_FAST_VARIANT_RE.search(hid.split("/", 1)[-1].casefold())),
                release_month(hrow.get("released")),
                int(hrow.get("_created_raw") or 0),
            )
        hosted_sorted = sorted(
            hosted_leads.values(), key=lambda r: r["_sort_key"], reverse=True
        )
        hosted_selected = _select_hosted_with_provider_diversity(
            hosted_sorted, max_per_provider=2, limit=top_closed
        )

    checked = datetime.now(timezone.utc).isoformat()
    any_live = any(feeds.values())
    for bucket in (merged_open, open_commercial, open_restricted, hosted_selected):
        for r in bucket:
            r["observed"] = checked

    inv_status["matched_count"] = inv_matched
    techniques = _select_techniques(
        task, matched_families, comfy_templates, compact=compact, privacy=privacy
    )
    direct_only = _direct_only_for_task(task, privacy, snapshot)

    compact_merged = [
        {"id": r["id"], "score": r["score"], "license_class": r["license_class"]}
        for r in merged_open
    ]
    report: dict[str, Any] = {
        "task": task,
        "checked_at": checked if any_live else None,
        "network_status": (
            "offline" if not any_live else "partial" if warnings else "live"
        ),
        "authority": "research only",
        "privacy": privacy,
        "optimize": optimize,
        "license_filter": license_filter,
        "sources": {} if compact else urls,
        "warnings": warnings,
        "candidates": (
            compact_merged
            if compact
            else [_clean_candidate(r, explain=explain, compact=False) for r in merged_open]
        ),
        "open_commercial_candidates": [
            _clean_candidate(r, explain=explain, compact=compact) for r in open_commercial
        ],
        "open_frontier_restricted_candidates": [
            _clean_candidate(r, explain=explain, compact=compact) for r in open_restricted
        ],
        "closed_source_candidates": [
            _clean_candidate(r, explain=explain, compact=compact) for r in hosted_selected
        ],
        "direct_only_candidates": direct_only,
        "techniques": techniques,
        "benchmark_snapshot_status": snap_status,
        "solapsvs_inventory_status": inv_status,
        "coverage_note": "" if compact else COVERAGE_NOTE,
        "limits": "Multi-axis research ranking combining live HF/LMArena/ComfyUI/OpenRouter/fal.ai feeds with dated snapshot metadata. Does not grant legal rights clearance, spend approval, or unmeasured VRAM fit.",
    }
    if privacy == "private":
        report["privacy_exclusion_reason"] = (
            "Private/unreleased IP restricted to local open-weight models on solapsvs; "
            "closed-source and direct-only hosted APIs excluded."
        )
    if explain:
        report["excluded_matches"] = sorted(set(excluded_hits))
    if snap_status.get("stale") and any_live:
        report["warnings"].append(
            f"benchmarks-snapshot.json stale (age_days={snap_status.get('age_days')} > {snap_status.get('max_age_days')})"
        )
    return report


def discover(
    export: dict[str, Any],
    feeds: dict[str, list[Any]],
    previous: dict[str, Any],
    errors: dict[str, str] | None = None,
) -> dict[str, Any]:
    checked = datetime.now(timezone.utc).isoformat()
    previous = previous if isinstance(previous, dict) else {}
    export = export if isinstance(export, dict) else {}
    err_map = errors if isinstance(errors, dict) else {}
    warnings = [
        f"{k} refresh failed ({err_map[k]})"
        if err_map.get(k)
        else f"{k} refresh failed"
        for k in URLS
        if not feeds.get(k)
    ]
    updates = {
        k: [
            r["html_url"]
            for r in feeds.get(k, [])
            if isinstance(r, dict) and "html_url" in r
        ]
        for k in UPDATES
    }
    raw_prev = previous.get("candidates")
    rows: dict[str, dict[str, Any]] = {
        r["id"]: r
        for r in (raw_prev if isinstance(raw_prev, list) else [])
        if isinstance(r, dict)
        and isinstance(r.get("id"), str)
        and r["id"]
        and not is_excluded_model(r["id"])[0]
        and all(isinstance(r.get(k), str) for k in ("evidence", "license_class"))
        and "source" in r
        and isinstance(r.get("tasks"), list)
    }
    raw_models = export.get("models")
    if raw_models is None:
        raw_models = []
    elif not isinstance(raw_models, list):
        warnings.append("invalid tracker export")
        raw_models = []
    for m in raw_models:
        if (
            not isinstance(m, dict)
            or not isinstance(m.get("id"), str)
            or not m.get("id")
        ):
            warnings.append("invalid tracker export entry")
            continue
        if is_excluded_model(m["id"], str(m.get("name") or ""))[0]:
            continue
        if not isinstance(m.get("category"), str) or m["category"] not in EXPORT:
            continue
        try:
            raw_metrics = m.get("metrics") or "{}"
            metrics = (
                json.loads(raw_metrics) if isinstance(raw_metrics, str) else raw_metrics
            )
            if not isinstance(metrics, dict):
                metrics = {}
        except ValueError:
            metrics = {}
        if rows.get(m["id"], {}).get("revision"):
            continue
        tracker_license = metrics.get("license", "unknown")
        tracker_terms = normalize_licenses(tracker_license)
        tracker_restricted = restriction_signal(tracker_terms)
        rows[m["id"]] = dict(
            id=m["id"],
            tasks=TASKS[EXPORT[m["category"]]],
            released=m.get("release_date"),
            date_basis="tracker",
            license=tracker_license,
            license_class="restricted" if tracker_restricted else "unknown",
            commercial="review required",
            resources=metrics.get("vram", "unknown"),
            compatibility="unknown",
            evidence="tracker" if m.get("source_url") else "unsourced",
            source=m.get("source_url"),
            observed=m.get("last_updated"),
        )
    for source in [*MEDIA, *sorted(PUBLISHERS)]:
        for item in feeds.get(source, []):
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("id"), str)
                or not item["id"]
            ):
                warnings.append(f"invalid {source} entry")
                continue
            if is_excluded_model(item["id"])[0]:
                continue
            try:
                pipeline = source if source in MEDIA else pipeline_for(item)
                if pipeline not in MEDIA:
                    continue
                candidate = classify(item, pipeline)
                candidate["observed"] = checked
                prior = rows.get(candidate["id"])
                if (
                    prior
                    and prior.get("observed") == checked
                    and prior.get("revision") == candidate.get("revision")
                ):
                    candidate["tasks"] = sorted(
                        set(prior["tasks"]).union(candidate["tasks"])
                    )
                rows[candidate["id"]] = candidate
            except (KeyError, TypeError, AttributeError):
                warnings.append(f"invalid {source} entry")

    def rank(c: dict[str, Any]) -> tuple[Any, ...]:
        return (
            c["evidence"] == "publisher",
            bool(c.get("manifest_listed")),
            bool(c.get("checkpoint_listed")),
            c["license_class"] in ("open-weight", "open-source"),
            bool(c["source"]),
            str(c.get("released") or ""),
            downloads(c.get("downloads")),
        )

    ranked = sorted(rows.values(), key=rank, reverse=True)
    ranked = [
        c for c in ranked if c["evidence"] in {"publisher", "tracker", "unsourced"}
    ] + [c for c in ranked if c["evidence"] == "community"][:500]
    ranked.sort(key=rank, reverse=True)

    hosted_prev = previous.get("closed_source_candidates")
    hosted_rows: dict[str, dict[str, Any]] = {
        r["id"]: r
        for r in (hosted_prev if isinstance(hosted_prev, list) else [])
        if isinstance(r, dict)
        and isinstance(r.get("id"), str)
        and r["id"]
        and not is_excluded_model(r["id"])[0]
    }
    for source, default_task in (
        ("openrouter-images", "edit"),
        ("openrouter-videos", "t2v"),
    ):
        for item in feeds.get(source, []):
            try:
                hrow = classify_hosted(item, default_task, source)
                if hrow is None:
                    continue
                clean = {k: v for k, v in hrow.items() if not k.startswith("_")}
                clean["observed"] = checked
                if source == "openrouter-images":
                    tasks = ["editorial", "photo", "product", "anime"]
                    if clean["capabilities"].get("supports_edit"):
                        tasks.insert(0, "edit")
                    clean["tasks"] = tasks
                elif source == "openrouter-videos":
                    tasks = []
                    if clean["capabilities"].get("supports_t2v"):
                        tasks.append("t2v")
                    if clean["capabilities"].get("supports_i2v"):
                        tasks.append("i2v")
                    clean["tasks"] = tasks or ["t2v"]
                hosted_rows[clean["id"]] = clean
            except (KeyError, TypeError, AttributeError, ValueError):
                warnings.append(f"invalid {source} entry")

    hosted_ranked = sorted(
        hosted_rows.values(),
        key=lambda r: (
            r.get("license_class") == "proprietary",
            not bool(_FAST_VARIANT_RE.search(r["id"].split("/", 1)[-1].casefold())),
            str(r.get("released") or ""),
            r.get("id", ""),
        ),
        reverse=True,
    )
    if any(c["evidence"] == "unsourced" for c in ranked):
        warnings.append("tracker entries lack primary sources")
    model_feeds_ok = any(feeds.get(k) for k in [*MEDIA, *PUBLISHERS, *HOSTED_URLS])
    if not model_feeds_ok and any(feeds.values()):
        warnings.append("no model feeds refreshed; cached candidates unverified")
    return dict(
        checked_at=checked if model_feeds_ok else previous.get("checked_at"),
        network_status="live"
        if all(feeds.get(k) for k in URLS)
        else "partial"
        if any(feeds.values())
        else "offline",
        warnings=warnings,
        candidates=ranked,
        closed_source_candidates=hosted_ranked,
        updates=updates,
        coverage_note=COVERAGE_NOTE,
        exported_at=export.get("exported_at"),
        authority="research only",
    )


def _offline_task_report(
    task: str,
    previous: dict[str, Any],
    cache_warnings: list[str],
    path: Path,
    *,
    privacy: str = "public",
    license_filter: str = "all",
    compact: bool = False,
) -> dict[str, Any]:
    """Serve cached candidates for --task <t> --offline with explicit unverified_offline flag."""
    raw_open = previous.get("candidates")
    raw_closed = previous.get("closed_source_candidates")
    open_cands: list[dict[str, Any]] = []
    if isinstance(raw_open, list):
        for c in raw_open:
            if not isinstance(c, dict) or not isinstance(c.get("id"), str):
                continue
            if is_excluded_model(c["id"])[0]:
                continue
            tasks = c.get("tasks")
            if isinstance(tasks, list) and tasks and task not in tasks:
                continue
            if license_filter == "permissive" and c.get("license_class") != "open-weight":
                continue
            open_cands.append(c)

    closed_cands: list[dict[str, Any]] = []
    if privacy != "private" and isinstance(raw_closed, list):
        for c in raw_closed:
            if not isinstance(c, dict) or not isinstance(c.get("id"), str):
                continue
            if is_excluded_model(c["id"])[0]:
                continue
            tasks = c.get("tasks")
            if isinstance(tasks, list) and tasks and task not in tasks:
                continue
            closed_cands.append(c)

    has_cached = bool(open_cands or closed_cands)
    snapshot = load_benchmarks_snapshot()
    warnings = [
        "Offline mode: cached candidates are unverified against live APIs. Keep verified local incumbent unless re-checked online.",
        *cache_warnings,
    ]
    report: dict[str, Any] = {
        "network_status": "offline_cached" if has_cached else "offline_empty",
        "unverified_offline": True,
        "authority": "research only",
        "attempted_at": datetime.now(timezone.utc).isoformat(),
        "task": task,
        "privacy": privacy,
        "license_filter": license_filter,
        "checked_at": previous.get("checked_at"),
        "cache": str(path),
        "candidates": open_cands[:10],
        "open_commercial_candidates": [
            c for c in open_cands if c.get("license_class") == "open-weight"
        ][:5],
        "open_frontier_restricted_candidates": [
            c for c in open_cands if c.get("license_class") != "open-weight"
        ][:5],
        "closed_source_candidates": closed_cands[:8],
        "direct_only_candidates": _direct_only_for_task(task, privacy, snapshot),
        "techniques": _select_techniques(
            task, set(), [], compact=compact, privacy=privacy
        ),
        "benchmark_snapshot_status": snapshot_staleness_status(snapshot),
        "warnings": warnings,
    }
    if compact:
        for bucket_key in (
            "candidates",
            "open_commercial_candidates",
            "open_frontier_restricted_candidates",
            "closed_source_candidates",
        ):
            report[bucket_key] = [
                _clean_candidate(c, explain=False, compact=True)
                for c in report[bucket_key]
            ]
    if privacy == "private":
        report["privacy_exclusion_reason"] = (
            "Private/unreleased IP restricted to local open-weight models on solapsvs."
        )
    return report


_ORIG_FETCH = fetch


def _try_compiled_brief(task: str, privacy: str) -> str | None:
    """Return fresh (<max_age_hours) compiled brief JSON if available on disk."""
    best: tuple[int, str] | None = None
    now_epoch = int(time.time())
    for base in (_COMPILED_CACHE_DIR, ROOT / "compiled"):
        card_path = base / "briefs" / f"{task}.{privacy}.json"
        if not card_path.is_file():
            continue
        try:
            raw = card_path.read_text(encoding="utf-8")
            doc = json.loads(raw)
        except (OSError, ValueError):
            continue
        if not isinstance(doc, dict):
            continue
        if doc.get("network_status") != "live":
            continue
        epoch = doc.get("compiled_epoch")
        ttl_h = int(doc.get("max_age_hours") or 36)
        if not isinstance(epoch, int):
            continue
        age_s = now_epoch - epoch
        if age_s < -300 or age_s > ttl_h * 3600:
            continue
        if best is None or epoch > best[0]:
            best = (epoch, raw)
    return best[1] if best is not None else None


def main() -> int:
    global _USE_HTTP_CACHE
    p = argparse.ArgumentParser()
    p.add_argument(
        "--output", type=Path, default=Path.home() / ".cache/mmfx/candidates.json"
    )
    p.add_argument(
        "--task",
        choices=sorted(RESEARCH),
        help="live research to stdout without changing the daily feed",
    )
    p.add_argument(
        "--privacy",
        choices=("public", "private"),
        default="public",
        help="private restricts output to local open-weight models only",
    )
    p.add_argument(
        "--license",
        dest="license_filter",
        choices=("all", "permissive"),
        default="all",
        help="filter open-weight candidates to permissive licenses only",
    )
    p.add_argument(
        "--optimize",
        choices=("quality", "balanced", "speed", "cost"),
        default="balanced",
        help="ranking weight profile across quality, speed, and cost axes",
    )
    p.add_argument(
        "--inventory",
        type=Path,
        default=None,
        help="optional path to read-only solapsvs-media-probe inventory JSON",
    )
    p.add_argument(
        "--compact",
        action="store_true",
        help="omit bulky source URL maps and secondary metadata fields",
    )
    p.add_argument(
        "--explain",
        action="store_true",
        help="include per-axis score_breakdown and excluded_matches audit trail",
    )
    p.add_argument(
        "--offline",
        action="store_true",
        help="report cache age without connecting; with --task serves offline_cached / offline_empty",
    )
    p.add_argument(
        "--live",
        action="store_true",
        help="bypass compiled brief fast-path and query live APIs directly",
    )
    p.add_argument(
        "--refresh",
        action="store_true",
        help="bypass compiled brief and HTTP disk cache to force live refresh",
    )
    args = p.parse_args()
    path = args.output
    prev_cache_flag = _USE_HTTP_CACHE
    if args.refresh or args.live:
        _USE_HTTP_CACHE = False
    try:
        if (
            args.task
            and args.compact
            and not args.offline
            and not args.live
            and not args.refresh
            and not args.explain
            and args.optimize == "balanced"
            and args.license_filter == "all"
            and args.inventory is None
            and urlopen is urllib.request.urlopen
            and fetch is _ORIG_FETCH
        ):
            compiled_raw = _try_compiled_brief(args.task, args.privacy)
            if compiled_raw is not None:
                print(compiled_raw)
                return 0

        lookup_warnings: list[str] = []
        if args.task and not args.offline:
            report = task_research(
                args.task,
                privacy=args.privacy,
                license_filter=args.license_filter,
                optimize=args.optimize,
                inventory_path=args.inventory,
                compact=args.compact,
                explain=args.explain,
            )
            lookup_warnings = report["warnings"]
            if report["network_status"] != "offline":
                if args.compact:
                    print(json.dumps(report, separators=(",", ":")))
                else:
                    print(json.dumps(report, indent=2))
                return (
                    0
                    if (report["candidates"] or report["closed_source_candidates"])
                    else 1
                )

        previous, cache_warnings = _load_cache(path)
        if args.offline and args.task:
            offline_report = _offline_task_report(
                args.task,
                previous,
                cache_warnings,
                path,
                privacy=args.privacy,
                license_filter=args.license_filter,
                compact=args.compact,
            )
            if args.compact:
                print(json.dumps(offline_report, separators=(",", ":")))
            else:
                print(json.dumps(offline_report, indent=2))
            return 0

        feeds: dict[str, list[Any]] = {}
        feed_errors: dict[str, str] = {}
        if not args.offline and not args.task:
            with ThreadPoolExecutor(max_workers=12) as pool:
                feeds = dict(
                    zip(URLS, pool.map(lambda k: fetch(k, URLS, feed_errors), URLS))
                )
        if not any(feeds.get(k) for k in [*MEDIA, *PUBLISHERS, *HOSTED_URLS]):
            offline_warnings = [
                "No live model metadata. Cache unverified. Check local incumbent only.",
                *cache_warnings,
                *lookup_warnings,
                *(f"{k} ({v})" for k, v in sorted(feed_errors.items())),
            ]
            print(
                json.dumps(
                    dict(
                        network_status="offline",
                        unverified_offline=True,
                        authority="research only",
                        attempted_at=datetime.now(timezone.utc).isoformat(),
                        task=args.task,
                        checked_at=previous.get("checked_at"),
                        cache=str(path),
                        candidates=[],
                        closed_source_candidates=[],
                        warnings=offline_warnings,
                    ),
                    separators=(",", ":") if args.compact else None,
                )
            )
            return 0 if args.offline else 1
        try:
            raw_export = json.loads((ROOT / "data/sota_export.json").read_bytes())
            export = (
                raw_export
                if isinstance(raw_export, dict)
                else {"models": [], "exported_at": None}
            )
        except (OSError, ValueError):
            export = {"models": [], "exported_at": None}
        report = discover(export, feeds, previous, feed_errors)
        if not export.get("exported_at"):
            report["warnings"].append("tracker export unavailable")
        try:
            _atomic_write_json(path, report)
        except (OSError, ValueError) as exc:
            print(f"::warning::Cannot save discovery report ({exc})")
            return 1
        for warning in set(report["warnings"]):
            print("::warning::" + warning)
        print(len(report["candidates"]), "research candidates")
        return int(any(not feed for feed in feeds.values()))
    finally:
        _USE_HTTP_CACHE = prev_cache_flag


if __name__ == "__main__":
    raise SystemExit(main())
