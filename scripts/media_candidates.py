"""Metadata-only discovery. No weights, remote code, prompts or production decisions."""

import argparse
import http.client
import json
import math
import os
import re
import socket
import ssl
import tempfile
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
MEDIA = {
    "image-text-to-image": ["edit", "editorial", "anime"],
    "text-to-image": ["photo", "editorial", "product", "anime"],
    "image-to-image": ["edit"],
    "text-to-video": ["t2v", "multishot"],
    "image-to-video": ["i2v", "multishot"],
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
}

RESEARCH = {
    **{
        task: pipeline
        for pipeline, tasks in MEDIA.items()
        for task in tasks
        if task != "multishot"
    },
    "llm": "text-generation",
    "tts": "text-to-speech",
    "stt": "automatic-speech-recognition",
}
TASKS = {
    **MEDIA,
    **{v: [k] for k, v in RESEARCH.items() if v not in MEDIA},
    "image-text-to-text": ["llm"],
}
SPECIALISTS = {
    "text-to-image": (
        "Qwen",
        "Tongyi-MAI",
        "OpenMOSS-Team",
        "black-forest-labs",
        "stabilityai",
        "meituan-longcat",
        "MiniMaxAI",
        "ideogram-ai",
        "krea",
        "zai-org",
    ),
    "image-to-image": ("Qwen", "black-forest-labs", "meituan-longcat"),
    "text-to-video": ("Wan-AI", "Lightricks", "tencent"),
    "image-to-video": ("Wan-AI", "Lightricks", "tencent"),
    "text-generation": ("Qwen", "mistralai", "deepseek-ai", "openai", "google"),
    "text-to-speech": ("Qwen", "ResembleAI", "hexgrad"),
    "automatic-speech-recognition": ("openai", "Qwen", "nvidia"),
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
    r"(?:^|[-_.])(decoder|vae|encoder|prompt[-_]?refine|controlnet|upscal\w*|imagesr|super[-_]?res\w*|face[-_]?swap|faceswap|rmbg|birefnet|layered|design[-_]?layer|inpaint\w*|outpaint\w*|embed\w*|rerank\w*)(?:$|[-_.])",
    re.IGNORECASE,
)
_LLM_TOY_OR_GUARD_RE = re.compile(
    r"(?:^|[-_.])(circuit[-_]?sparsity|safeguard|guard|shield|reward|agentworld|ocr)(?:$|[-_.])",
    re.IGNORECASE,
)
_BASE_ONLY_RE = re.compile(r"(?:^|[-_.])(base|pretrain)(?:$|[-_.])", re.IGNORECASE)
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
    "llm": ("openrouter-models", "https://openrouter.ai/api/v1/models"),
    "tts": ("openrouter-models", "https://openrouter.ai/api/v1/models"),
    "stt": ("openrouter-models", "https://openrouter.ai/api/v1/models"),
}
TECHNIQUES_BY_TASK = {
    "edit": [
        "Multi-reference identity conditioning (2-14 refs on hosted APIs or multi-ref local editors like Qwen-Image-Edit-2511 / FLUX.2)",
        "Reference isolation and neutral-background preprocessing before editing (prevents warm/parchment tint bleed and layout coupling)",
        "Structural conditioning (Canny/Depth/Pose ControlNet) when pure prompt editing stays silhouette-locked",
        "Sweep full-step CFG vs distilled 4-8 step Lightning/Turbo LoRAs and verify pose change with silhouette IoU plus border checks",
    ],
    "anime": [
        "Style-locked turnaround and expression sheets on flat neutral grounds with programmatic panel/gutter checks",
        "Keep private/unreleased IP strictly on local open-source weights; benchmark closed-source frontier models only on non-private assets",
        "Multi-reference character lock and explicit diversity matrix before batch generation",
    ],
    "editorial": [
        "Two-stage workflow: high-aesthetic Stage-1 generator (open or closed) into a deterministic Stage-2 archival print/dither/palette engine",
        "Native vector/SVG generation (Recraft Vector, Unlimited-SVG) for clean diagrams and icons",
        "Multi-seed 4-up contact sheets plus automated ink/palette/sharpness QA before visual sign-off",
    ],
    "photo": [
        "Prompt upsampling plus native high-resolution (2K/4K) or two-stage latent/pixel upscaling (SeedVR2 / FLUX Upscale)",
        "Matched-seed open-vs-closed quality comparisons before adopting a new model family",
    ],
    "product": [
        "Multi-reference product preservation with native transparent-background output or SAM3 segmentation",
        "Controlled lighting/color verification against brand hex pins before batch scaling",
    ],
    "t2v": [
        "Camera-control conditioning / LoRAs (dolly, jib, pan) vs native synchronized audio-video generation",
        "Compare distilled 4-8 step workflows against full-step MoE/offloaded runs and measure peak VRAM locally",
        "Check both local open-weight (Wan 2.2, LTX-2.5) and hosted frontier APIs (Seedance 2.6, Veo 3.1, FLUX 3.1 Video, Runway) when privacy and budget allow",
    ],
    "i2v": [
        "First-frame and last-frame keyframe interpolation for shot continuity",
        "Single-start-frame reference collage + trim for multi-character action scenes",
        "Motion-quality and temporal-stability checks across matched seeds before scaling",
    ],
    "llm": [
        "Verify installed SDK/library versions with context7 + official docs before writing integration code",
        "Separate cheap/fast routing models from frontier reasoning models with explicit spend caps",
    ],
    "tts": [
        "Voice-design / zero-shot voice cloning checks with pronunciation and pacing QA on domain terms",
    ],
    "stt": [
        "Benchmark word error rate on domain jargon and accented speech before replacing the incumbent transcriber",
    ],
}
COVERAGE_NOTE = (
    "Open-source candidates come from live Hugging Face public APIs; closed-source/hosted "
    "candidates come from OpenRouter's live public catalogs (covering Google, OpenAI, BFL, "
    "ByteDance, Runway, MiniMax, Meta, Recraft, Sourceful, Alibaba, xAI, Krea, Microsoft). "
    "Check official vendor docs separately for direct-only ecosystems not listed on OpenRouter "
    "(e.g. Midjourney, Kling direct, ElevenLabs, Adobe Firefly)."
)
_HOSTED_UTILITY_RE = re.compile(
    r"(?:^|[-_./])(remove[-_]?background|upscal\w*|panorama|video[-_]?edit|avatar)(?:$|[-_./])",
    re.IGNORECASE,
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


class _IPv4HTTPSConnection(http.client.HTTPSConnection):
    """Prefer IPv4 and fail over quickly across DNS A/AAAA addresses if one stalls."""

    def connect(self):
        last_err = None
        read_timeout = self.timeout if isinstance(self.timeout, (int, float)) else 18.0
        connect_timeout = min(float(read_timeout), 2.5)
        for af in (socket.AF_INET, socket.AF_INET6):
            try:
                infos = socket.getaddrinfo(self.host, self.port, af, socket.SOCK_STREAM)
            except OSError as exc:
                last_err = exc
                continue
            for family, socktype, proto, _, sockaddr in infos:
                sock = None
                try:
                    sock = socket.socket(family, socktype, proto)
                    sock.settimeout(connect_timeout)
                    sock.connect(sockaddr)
                    wrapped = self._context.wrap_socket(
                        sock, server_hostname=self.host
                    )
                    wrapped.settimeout(read_timeout)
                    self.sock = wrapped
                    return
                except OSError as exc:
                    last_err = exc
                    if sock is not None:
                        sock.close()
        if last_err is not None:
            raise last_err
        raise OSError(f"unable to resolve {self.host}")


_SSL_CONTEXT = ssl.create_default_context()


class _IPv4HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_IPv4HTTPSConnection, req, context=_SSL_CONTEXT)


def _open_url(req, timeout=18):
    if urlopen is not urllib.request.urlopen:
        return urlopen(req, timeout=timeout)
    return urllib.request.build_opener(_IPv4HTTPSHandler()).open(req, timeout=timeout)


def fetch(k, urls=URLS, errors=None):
    attempts = 2 if urlopen is urllib.request.urlopen else 1
    reason = "network error"
    for attempt in range(attempts):
        try:
            with _open_url(
                Request(urls[k], headers={"User-Agent": "media-discovery/1"}),
                timeout=18,
            ) as r:
                payload = json.loads(r.read(12000000))
            items = payload.get("data") if isinstance(payload, dict) else payload
            if isinstance(items, list) and items:
                return items
            reason = "no matches" if items == [] else "invalid payload"
            break
        except HTTPError as exc:
            reason = f"HTTP {exc.code}"
            break
        except OSError:
            reason = "network error"
            if attempt + 1 < attempts:
                continue
        except ValueError:
            reason = "invalid payload"
            break
    if errors is not None:
        errors[k] = reason
    return []


def _load_cache(path):
    warnings = []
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


def _atomic_write_json(path, payload):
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


def is_gated(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().casefold() not in {"", "false", "0", "no", "none"}
    return bool(value)


def normalize_licenses(value):
    terms = value if isinstance(value, list) else [value]
    return {
        str(t).strip().casefold()
        for t in terms
        if t is not None and str(t).strip().casefold() not in UNKNOWN_LICENSES
    }


def restriction_signal(terms):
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


def _list_tags(item):
    raw = item.get("tags")
    if not isinstance(raw, list):
        return []
    return [t for t in raw if isinstance(t, str)]


def downloads(value):
    # Public statistics are optional and do not prove model quality.
    return value if type(value) is int and value > 0 else 0


def base_models_for(item, card, tags):
    raw = card.get("base_model")
    found = (
        list(raw) if isinstance(raw, list) else ([raw] if isinstance(raw, str) else [])
    )
    for tag in tags:
        if tag.startswith("base_model:"):
            found.append(tag.split(":", 2)[-1])
    return [b.strip() for b in found if isinstance(b, str) and b.strip()]


def is_quantized_repo(ident, card, tags, lib):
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


def tasks_for(item, pipeline):
    tasks = set(TASKS.get(pipeline, ()))
    lower_tags = {t.casefold() for t in _list_tags(item)}
    if pipeline in {
        "text-to-image",
        "image-text-to-image",
        "image-to-image",
        "any-to-any",
    } and ("image-editing" in lower_tags or "image-to-image" in lower_tags):
        tasks.add("edit")
    if pipeline in {"text-to-video", "image-to-video"}:
        if "image-to-video" in lower_tags:
            tasks.update({"i2v", "multishot"})
        if "text-to-video" in lower_tags:
            tasks.update({"t2v", "multishot"})
    return sorted(tasks)


def task_fit_score(item, row, task):
    """Return (is_mismatch, fit_score) separating hard mismatches from soft variant preferences."""
    repo_name = row["id"].split("/", 1)[-1].casefold()
    tags = _list_tags(item)
    lower_tags = {t.casefold() for t in tags}
    card = item.get("cardData") if isinstance(item.get("cardData"), dict) else {}
    lib = str(item.get("library_name") or "").strip().casefold()
    pt = str(item.get("pipeline_tag") or "").strip().casefold()
    mismatch = bool(_UTILITY_RE.search(repo_name))
    score = 0
    if is_quantized_repo(row["id"], card, tags, lib):
        score -= 2
        if row["evidence"] != "publisher":
            mismatch = True
    if _DEV_VARIANT_RE.search(repo_name):
        score -= 1
    if task == "edit":
        if (
            pt == "image-to-image"
            or "image-editing" in lower_tags
            or "edit" in repo_name
        ):
            score += 2
        elif pt == "image-text-to-image":
            score += 1
    elif task == "anime":
        if any(k in repo_name for k in ("anime", "manga", "illustrat")) or bool(
            lower_tags & {"anime", "manga", "illustration"}
        ):
            score += 2
        elif "photorealistic" in lower_tags or "photo" in repo_name:
            score -= 1
    elif task in {"photo", "product"}:
        if "photorealistic" in lower_tags or "photo" in repo_name:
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
            score -= 1
    elif task == "llm":
        is_base_only = bool(_BASE_ONLY_RE.search(repo_name)) and not any(
            k in repo_name for k in ("instruct", "chat", "coder")
        )
        if _LLM_TOY_OR_GUARD_RE.search(repo_name) or is_base_only:
            mismatch = True
            score -= 3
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


def release_month(timestamp):
    text = str(timestamp or "")
    if len(text) >= 7:
        try:
            return (int(text[:4]), int(text[5:7]))
        except ValueError:
            pass
    return (0, 0)


def classify(item, pipeline):
    card = item.get("cardData") if isinstance(item.get("cardData"), dict) else {}
    tags = _list_tags(item)
    tag_licenses = [
        s[8:] for s in tags if s.casefold().startswith("license:") and s[8:].strip()
    ]
    raw_license = card.get("license")
    if raw_license is None or raw_license == "" or raw_license == []:
        license = (
            tag_licenses[0]
            if len(tag_licenses) == 1
            else tag_licenses
            if tag_licenses
            else "unknown"
        )
    else:
        license = raw_license
    ident = item["id"]
    org = ident.split("/")[0]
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
    known = (
        bool(normalized)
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
    weight_files = [f for f in files if f.endswith((".safetensors", ".gguf"))]
    weights = bool(weight_files)
    relation = str(card.get("base_model_relation") or "").strip().casefold()
    is_adapter = (
        "adapter_config.json" in files
        or lib == "peft"
        or relation == "adapter"
        or (
            bool(weight_files)
            and "model_index.json" not in files
            and all(
                "adapter" in f.casefold() or "lora" in f.casefold()
                for f in weight_files
            )
        )
    )
    # Require evidence of a packaged pipeline. A decoder or adapter can carry the
    # same task tag as a full model. Single-file weights require separate review.
    if pipeline in MEDIA and pipeline != "image-text-to-image":
        has_manifest = "model_index.json" in files or (
            "config.json" in files
            and lib not in {"", "unknown", "diffusers", "peft", "model optimizer"}
        )
    else:
        has_manifest = "config.json" in files or "model_index.json" in files
    return dict(
        manifest_listed=has_manifest and not is_adapter,
        card_listed="README.md" in files,
        id=ident,
        tasks=tasks_for(item, pipeline),
        released=item.get("createdAt"),
        last_modified=item.get("lastModified"),
        date_basis="repository creation",
        license=license,
        license_name=license_name,
        gated=gated,
        license_class="restricted"
        if gated or restricted
        else "open-weight"
        if known and weights
        else "unknown",
        commercial="review required",
        resources=card.get("hardware", "unknown"),
        compatibility=item.get("library_name", "unknown"),
        revision=item.get("sha"),
        checkpoint_listed=weights,
        evidence="publisher" if official else "community",
        source="https://huggingface.co/" + ident,
        downloads=downloads(item.get("downloads")),
    )


def pipeline_for(item):
    pt = item.get("pipeline_tag")
    tags = [t.casefold() for t in _list_tags(item)]
    if not isinstance(pt, (str, type(None))):
        return None
    if pt in TASKS:
        return pt
    if pt == "any-to-any" and ("image-editing" in tags or "image-to-image" in tags):
        return "image-to-image"
    if pt:
        return pt
    return next(
        (tag for tag in MEDIA if tag in tags),
        "image-to-image" if "image-editing" in tags else None,
    )


def _hosted_modality_names(raw):
    names = []
    if isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, str):
                names.append(entry.strip().casefold())
            elif isinstance(entry, dict) and isinstance(entry.get("type"), str):
                names.append(entry["type"].strip().casefold())
    return names


def _hosted_max_refs(item):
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


def _iso_from_unix(value):
    if isinstance(value, (int, float)) and value > 0:
        return datetime.fromtimestamp(value, tz=timezone.utc).isoformat()
    return None


def classify_hosted(item, task, source_key):
    """Classify one OpenRouter public catalog entry for a task, or return None if inapplicable."""
    if not isinstance(item, dict):
        return None
    # Ignore Hugging Face repo fixtures if tests monkeypatch media.fetch uniformly.
    if "siblings" in item or ("sha" in item and "created" not in item):
        return None
    ident = item.get("id")
    if not isinstance(ident, str) or "/" not in ident:
        return None
    if ident.startswith("openrouter/") or ":" in ident:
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
    supports_i2v = ("image" in in_mods) or bool(frame_images)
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
        if is_utility:
            return None
        if task == "t2v" and not supports_t2v:
            return None
        if task == "i2v" and not supports_i2v:
            return None
    elif source_key == "openrouter-models":
        if task == "llm":
            if "text" not in out_mods or "image" in out_mods or "video" in out_mods:
                return None
        elif task == "tts":
            if "audio" not in out_mods:
                return None
        elif task == "stt":
            if "audio" not in in_mods:
                return None

    is_open = item.get("is_open_weight") is True
    created_raw = item.get("created")
    released = _iso_from_unix(created_raw)
    caps = {}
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
        if "edit" in slug_cf:
            fit += 2
        if max_refs >= 8:
            fit += 2
        elif max_refs >= 1:
            fit += 1
    elif task == "editorial":
        if is_vector or max_refs >= 4:
            fit += 1
    elif task == "product" and transparent_bg:
        fit += 2
    elif task in {"t2v", "i2v"}:
        if item.get("generate_audio"):
            fit += 1
        if task == "i2v" and len(frame_images) >= 2:
            fit += 2
    if item.get("benchmarks"):
        fit += 1

    row = {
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
        "pricing": item.get("pricing") or item.get("pricing_skus") or {},
        "evidence": "openrouter-catalog",
        "source": "https://openrouter.ai/" + ident,
        "_rank": (
            not is_open,
            fit,
            release_month(released),
            int(created_raw) if isinstance(created_raw, (int, float)) else 0,
        ),
    }
    if isinstance(item.get("benchmarks"), dict) and item["benchmarks"]:
        row["benchmarks"] = item["benchmarks"]
    return row


def task_research(task):
    """Query public metadata only (open-source HF + hosted OpenRouter). Never send prompts."""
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
    urls = {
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
    if task == "anime":
        urls["anime"] = base + urlencode(
            {
                **params,
                "pipeline_tag": "text-to-image",
                "filter": "anime",
                "sort": "trendingScore",
            }
        )
    for name in SPECIALISTS[pipeline]:
        urls[name] = base + urlencode({**params, "author": name})
    hosted_source = HOSTED_TASK_SOURCES.get(task)
    if hosted_source is not None:
        urls[hosted_source[0]] = hosted_source[1]
    errors = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        feeds = dict(zip(urls, pool.map(lambda name: fetch(name, urls, errors), urls)))
    leads = {}
    scores = {}
    hosted_leads = {}
    warnings = []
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
        if source.startswith("openrouter-"):
            for item in entries:
                try:
                    hrow = classify_hosted(item, task, source)
                    if hrow is not None:
                        hosted_leads[hrow["id"]] = hrow
                except (AttributeError, KeyError, TypeError, ValueError):
                    warnings.append(f"{source} invalid entry")
            continue
        for item in entries:
            try:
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
                scores[ident] = task_fit_score(item, row, task)
            except (AttributeError, KeyError, TypeError):
                warnings.append(f"{source} invalid entry")

    def rank_lead(row):
        mismatch, fit = scores[row["id"]]
        dl = row["downloads"]
        return (
            not mismatch,
            row["evidence"] == "publisher",
            row["license_class"] == "open-weight",
            fit,
            bool(row.get("card_listed")),
            release_month(row.get("released")),
            int(math.log10(dl + 1)),
            str(row.get("last_modified") or row.get("released") or ""),
        )

    ranked = sorted(leads.values(), key=rank_lead, reverse=True)
    selected = {}
    for row in ranked:
        selected.setdefault(row["id"].split("/")[0].casefold(), row)

    hosted_ranked = sorted(
        hosted_leads.values(), key=lambda r: r["_rank"], reverse=True
    )
    hosted_selected = {}
    for hrow in hosted_ranked:
        clean = {k: v for k, v in hrow.items() if k != "_rank"}
        hosted_selected.setdefault(clean["provider"].casefold(), clean)

    checked = datetime.now(timezone.utc).isoformat()
    for row in selected.values():
        row["observed"] = checked
    for hrow in hosted_selected.values():
        hrow["observed"] = checked
    return {
        "task": task,
        "checked_at": checked if any(feeds.values()) else None,
        "network_status": (
            "offline" if not any(feeds.values()) else "partial" if warnings else "live"
        ),
        "authority": "research only",
        "sources": urls,
        "warnings": warnings,
        "candidates": list(selected.values())[:5],
        "closed_source_candidates": list(hosted_selected.values())[:8],
        "techniques": list(TECHNIQUES_BY_TASK.get(task, ())),
        "coverage_note": COVERAGE_NOTE,
        "limits": "Sample of recent open-weight repositories and hosted API catalog entries. No ranking of quality, rights clearance, spend approval, or local runtime proof.",
    }


def discover(export, feeds, previous, errors=None):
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
    rows = {
        r["id"]: r
        for r in (raw_prev if isinstance(raw_prev, list) else [])
        if isinstance(r, dict)
        and isinstance(r.get("id"), str)
        and r["id"]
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
        # A tracker export must never replace a more specific publisher revision.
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

    def rank(c):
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
    hosted_rows = {
        r["id"]: r
        for r in (hosted_prev if isinstance(hosted_prev, list) else [])
        if isinstance(r, dict) and isinstance(r.get("id"), str) and r["id"]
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
                clean = {k: v for k, v in hrow.items() if k != "_rank"}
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


def main():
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
        "--offline",
        action="store_true",
        help="report cache age without connecting or updating",
    )
    args = p.parse_args()
    path = args.output
    lookup_warnings = []
    if args.task and not args.offline:
        report = task_research(args.task)
        lookup_warnings = report["warnings"]
        if report["network_status"] != "offline":
            print(json.dumps(report, indent=2))
            return (
                0
                if (report["candidates"] or report["closed_source_candidates"])
                else 1
            )
    previous, cache_warnings = _load_cache(path)
    feeds = {}
    feed_errors = {}
    if not args.offline and not args.task:
        with ThreadPoolExecutor(max_workers=4) as pool:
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
                    authority="research only",
                    attempted_at=datetime.now(timezone.utc).isoformat(),
                    task=args.task,
                    checked_at=previous.get("checked_at"),
                    cache=str(path),
                    candidates=[],
                    closed_source_candidates=[],
                    warnings=offline_warnings,
                )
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


if __name__ == "__main__":
    raise SystemExit(main())
