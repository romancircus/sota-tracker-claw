#!/usr/bin/env python3
"""Targeted, version-specific official prompt guide lookup (read-only metadata).

Stdlib-only, Python >= 3.9 compatible. Never executes downloaded notebooks or
remote code, never forwards caller text to external endpoints, and never
silently substitutes another model version.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import json
from os import environ
from pathlib import Path
import re
import sys
import threading
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote, urlparse
import urllib.request
from urllib.request import urlopen

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent

try:
    from scripts import _http_transport as _TRANSPORT_MOD
except ImportError:
    if str(SCRIPT_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPT_DIR))
    import _http_transport as _TRANSPORT_MOD  # type: ignore[no-redef]

_COMPILED_CACHE_DIR = Path.home() / ".cache/sota-advisor/compiled"
_PIN_CACHE_TTL_SECONDS = 86400.0
_GH_TOKEN_LOCK = threading.Lock()
_GH_TOKEN_CACHE: dict[tuple[bool, str, str], tuple[str | None, str]] = {}


def _resolve_default_registry() -> Path:
    candidates = (
        SKILL_ROOT / "references" / "guides" / "_index.json",
        SKILL_ROOT / "data" / "guides" / "_index.json",
        SKILL_ROOT / "references" / "prompt-guides.json",
    )
    for cand in candidates:
        if cand.exists():
            return cand
    return candidates[1]


DEFAULT_REGISTRY = _resolve_default_registry()

ALLOWED_HOSTS = frozenset(
    {
        "api.github.com",
        "github.com",
        "huggingface.co",
        "aistudio.google.com",
        "ai.google.dev",  # reserved official Google redirect target
        "docs.cloud.google.com",
        "docs.bfl.ai",
        "docs.bfl.ml",  # reserved official BFL redirect target
        "developers.openai.com",
        "openrouter.ai",
        "docs.midjourney.com",
        "kling.ai",
        "developer.ideogram.ai",
        "www.recraft.ai",
        "docs.recraft.ai",  # reserved official Recraft redirect target
        "docs.dev.runwayml.com",
        "help.runwayml.com",
        "platform.minimax.io",
    }
)
LOCAL_VENDOR_ID_KEYS = frozenset({"huggingface", "huggingface_native", "github"})
MAX_DOC_BYTES = 1_000_000
MAX_JSON_BYTES = 2_000_000
MAX_QUERY_LEN = 120
MAX_REDIRECTS = 5
DEFAULT_CONNECT_TIMEOUT = 3.0
DEFAULT_TLS_HANDSHAKE_TIMEOUT = 8.0
DEFAULT_READ_TIMEOUT = 20.0
DEFAULT_MAX_RETRIES = 3
DEFAULT_BACKOFF_SECONDS = (0.5, 1.5)
DEFAULT_REVIEW_CADENCE_DAYS = 30
_RETRYABLE_HTTP_CODES = frozenset({429, 502, 503, 504})

# Safe printable public model ID / display name / alias characters only.
# Rejects newlines, URLs ("://" checked explicitly), query strings, quotes, etc.
_SAFE_QUERY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/ \-\[\](),+]{0,119}$")
_SHA40_RE = re.compile(r"^[a-f0-9]{40}$")
_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,119}$")
_TOKEN_RE = re.compile(r"^[\x21-\x7e]+$")
_BEARER_SECRET_RE = re.compile(r"(?i)\bBearer\s+[^\s'\"]+")
_GH_TOKEN_LITERAL_RE = re.compile(r"\b(?:gh[opusr]_|github_pat_)[A-Za-z0-9_]+")
_SEP_FOLD_RE = re.compile(r"[-_\s.]+")

_RELATED_STOPWORDS = frozenset(
    {
        "image",
        "images",
        "video",
        "videos",
        "edit",
        "editing",
        "flash",
        "pro",
        "lite",
        "turbo",
        "base",
        "dev",
        "preview",
        "fast",
        "max",
        "prime",
        "mini",
        "model",
        "models",
        "generate",
        "google",
        "openai",
        "alibaba",
        "bytedance",
        "minimax",
        "meta",
        "black",
        "forest",
        "labs",
        "comfy",
        "org",
        "diffusers",
        "2025",
        "2026",
        "2027",
        "fp8",
        "bf16",
        "fp16",
        "int8",
        "convrot",
        "safetensors",
        "distilled",
        "pruned",
    }
)

_DEFAULT_DEPRECATED_PATTERNS: tuple[dict[str, str], ...] = (
    {
        "pattern": r"^(?:google/)?imagen(?:[-_\s.]?\d+(?:\.\d+)?(?:[-_\s.](?:generate|fast|ultra)[-_\s.]?\d*)?)?$",
        "message": "Imagen models are shut down in the Gemini API per official Google AI docs (https://aistudio.google.com/docs/image-generation). Do not draft new Imagen requests; choose a verified Nano Banana version explicitly.",
        "related_family": "nano banana",
    },
    {
        "pattern": r"^(?:google/)?veo[-_\s.]?3\.?1(?:[-_\s.](?:fast|lite))?[-_\s.]generate[-_\s.]preview$",
        "message": "Veo 3.1 Preview in the Gemini API was shut down on October 22, 2026. Choose Veo 3.1 GA (veo-3.1-generate-001 / veo-3.1-lite-generate-001) or Gemini Omni 1.2 Flash (gemini-omni-1.2-flash) explicitly.",
        "related_family": "veo",
    },
)


class _SafeRedirectHandler(_TRANSPORT_MOD._SafeRedirectHandler):
    """Validate every redirect target against ALLOWED_HOSTS before opening a socket."""

    def __init__(self) -> None:
        super().__init__(allowed_hosts=ALLOWED_HOSTS)


def _build_safe_opener() -> urllib.request.OpenerDirector:
    """Minimal HTTPS-only opener without ProxyHandler, FileHandler, FTPHandler, or DataHandler."""
    return _TRANSPORT_MOD.build_safe_opener(allowed_hosts=ALLOWED_HOSTS)


def _validate_url(url: str) -> None:
    _TRANSPORT_MOD.validate_url(url, allowed_hosts=ALLOWED_HOSTS)


def _validate_repo(repo: Any) -> str:
    if not isinstance(repo, str) or not _REPO_RE.fullmatch(repo) or ".." in repo:
        raise ValueError(f"invalid repository identifier: {repo!r}")
    return repo


def _validate_branch(branch: Any) -> str:
    if (
        not isinstance(branch, str)
        or not _BRANCH_RE.fullmatch(branch)
        or ".." in branch
        or "//" in branch
        or branch.endswith("/")
    ):
        raise ValueError(f"invalid branch identifier: {branch!r}")
    return branch


def _validate_github_path(path: Any) -> str:
    if (
        not isinstance(path, str)
        or not path
        or "\\" in path
        or path.startswith("/")
        or path.endswith("/")
        or "//" in path
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in path)
    ):
        raise ValueError(f"invalid GitHub file path: {path!r}")
    segments = path.split("/")
    if any(seg in {"", ".", ".."} for seg in segments):
        raise ValueError(f"invalid GitHub file path: {path!r}")
    return path


def _redact_secrets(text: str, github_token: str | None = None) -> str:
    """Scrub any token or Bearer credential from warning strings before serialization."""
    return str(_TRANSPORT_MOD.redact_secrets(text, extra_secrets=github_token))


def _has_external_vendor_ids(entry: dict[str, Any]) -> bool:
    return any(
        key not in LOCAL_VENDOR_ID_KEYS for key in (entry.get("vendor_ids") or {})
    )


def _filter_vendor_ids(
    entry: dict[str, Any], *, privacy: str
) -> tuple[dict[str, Any], list[str]]:
    raw = dict(entry.get("vendor_ids") or {})
    if privacy != "private":
        return raw, []
    filtered = {k: v for k, v in raw.items() if k in LOCAL_VENDOR_ID_KEYS}
    omitted = sorted(k for k in raw if k not in LOCAL_VENDOR_ID_KEYS)
    return filtered, omitted


def _execution_host_for(entry: dict[str, Any], *, privacy: str = "public") -> str:
    explicit = entry.get("execution_host")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    if entry.get("deployment") == "local-open-weight":
        if privacy == "public" and _has_external_vendor_ids(entry):
            return "solapsvs (Tailscale, 32 GB RTX 5090); optional hosted API for non-private briefs only"
        return "solapsvs (Tailscale, 32 GB RTX 5090)"
    if entry.get("deployment") == "hosted-api":
        return "external-hosted-api (non-private briefs only)"
    return "unknown"


def _get_github_token(*, use_gh_cli: bool = True) -> tuple[str | None, str]:
    """Resolve and memoize an optional read-only GitHub token without exposing it."""
    env_gh = (environ.get("GITHUB_TOKEN") or "").strip()
    env_alt = (environ.get("GH_TOKEN") or "").strip()
    cache_key = (bool(use_gh_cli), env_gh, env_alt)
    with _GH_TOKEN_LOCK:
        cached = _GH_TOKEN_CACHE.get(cache_key)
    if cached is not None:
        return cached
    if env_gh or env_alt:
        val = env_gh or env_alt
        res: tuple[str | None, str] = (
            (val, "env") if _TOKEN_RE.fullmatch(val) else (None, "unauthenticated")
        )
    elif not use_gh_cli:
        res = (None, "unauthenticated")
    else:
        res = _TRANSPORT_MOD.get_github_token(use_gh_cli=True)
    with _GH_TOKEN_LOCK:
        _GH_TOKEN_CACHE[cache_key] = res
    return res


class _FetchCache:
    """Thread-safe singleflight per-invocation GET cache deduplicating concurrent requests."""

    def __init__(self, *, use_disk_cache: bool = False) -> None:
        self._lock = threading.Lock()
        self._store: dict[tuple[str, str, int], tuple[int, str, dict[str, str], bytes]] = {}
        self._errors: dict[tuple[str, str, int], Exception] = {}
        self._inflight: dict[tuple[str, str, int], threading.Event] = {}
        self.use_disk_cache = bool(use_disk_cache)

    def get_or_fetch(
        self,
        url: str,
        *,
        accept: str,
        max_bytes: int,
        timeout: float,
        github_token: str | None,
    ) -> tuple[int, str, dict[str, str], bytes]:
        key = (url, accept, max_bytes)
        while True:
            with self._lock:
                if key in self._store:
                    return self._store[key]
                if key in self._errors:
                    raise self._errors[key]
                evt = self._inflight.get(key)
                if evt is None:
                    evt = threading.Event()
                    self._inflight[key] = evt
                    leader = True
                else:
                    leader = False
            if not leader:
                evt.wait()
                continue
            try:
                res = _http_get(
                    url,
                    accept=accept,
                    max_bytes=max_bytes,
                    timeout=timeout,
                    github_token=github_token,
                    use_cache=self.use_disk_cache,
                    cache_ttl_seconds=_PIN_CACHE_TTL_SECONDS if self.use_disk_cache else None,
                )
            except Exception as exc:
                with self._lock:
                    self._errors[key] = exc
                    self._inflight.pop(key, None)
                    evt.set()
                raise
            with self._lock:
                self._store[key] = res
                self._inflight.pop(key, None)
                evt.set()
            return res


def _http_get(
    url: str,
    *,
    accept: str = "*/*",
    max_bytes: int = MAX_DOC_BYTES,
    timeout: float = DEFAULT_READ_TIMEOUT,
    github_token: str | None = None,
    use_cache: bool = False,
    cache_ttl_seconds: float | None = None,
) -> tuple[int, str, dict[str, str], bytes]:
    _validate_url(url)
    host = (urlparse(url).hostname or "").casefold()
    if github_token and host == "api.github.com":
        if not isinstance(github_token, str) or not _TOKEN_RE.fullmatch(github_token):
            raise ValueError("refusing malformed GitHub token")
    use_custom_urlopen = urlopen is not urllib.request.urlopen
    return _TRANSPORT_MOD.http_get(
        url,
        accept=accept,
        user_agent="prompt-guides-lookup/2 (read-only metadata)",
        max_bytes=max_bytes,
        timeout=timeout,
        allowed_hosts=ALLOWED_HOSTS,
        github_token=github_token,
        urlopen_fn=urlopen if use_custom_urlopen else None,
        use_cache=(use_cache and not use_custom_urlopen),
        cache_ttl_seconds=cache_ttl_seconds,
    )


def _normalize_key(raw: str) -> str:
    return re.sub(r"\s+", " ", raw.strip()).casefold()


def _fold_key(raw: str) -> str:
    """Fold separator punctuation (-, _, ., whitespace) while preserving '/' org boundaries."""
    parts = [
        _SEP_FOLD_RE.sub(" ", seg.strip()).strip()
        for seg in raw.strip().casefold().split("/")
    ]
    return "/".join(p for p in parts if p)


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def load_registry(path: Path | None = None) -> dict[str, Any]:
    """Load either a modular guides directory/_index.json or a single legacy JSON file."""
    target = path if path is not None else _resolve_default_registry()
    if target.is_dir():
        target = target / "_index.json"
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("invalid prompt guide registry format")

    # Modular schema v2 index referencing per-family files
    if isinstance(data.get("files"), list):
        base_dir = target.parent
        models: list[dict[str, Any]] = []
        seen_cids: set[str] = set()
        for rel in data["files"]:
            if not isinstance(rel, str) or ".." in Path(rel).parts or Path(rel).is_absolute():
                raise ValueError(f"invalid modular guide file reference: {rel!r}")
            fpath = (base_dir / rel).resolve()
            if not str(fpath).startswith(str(base_dir.resolve())):
                raise ValueError(f"guide file escapes registry root: {rel!r}")
            chunk = json.loads(fpath.read_text(encoding="utf-8"))
            if not isinstance(chunk, dict) or not isinstance(chunk.get("models"), list):
                raise ValueError(f"invalid modular guide file format: {rel}")
            for entry in chunk["models"]:
                cid = entry.get("canonical_id")
                if not isinstance(cid, str) or not cid:
                    raise ValueError(f"missing canonical_id in {rel}")
                if cid in seen_cids:
                    raise ValueError(f"duplicate canonical_id {cid!r} across modular guides")
                seen_cids.add(cid)
                models.append(entry)
        merged = dict(data)
        merged["models"] = models
        return merged

    if not isinstance(data.get("models"), list):
        raise ValueError("invalid prompt guide registry format")
    return data


def _load_inventory_filenames(inventory_path: Path | None) -> set[str] | None:
    """Extract lowercase artifact basenames from solapsvs-media-probe JSON (or flat list)."""
    if inventory_path is None:
        return None
    raw = json.loads(inventory_path.read_text(encoding="utf-8"))
    names: set[str] = set()
    incomplete_prefixes: list[str] = []
    if isinstance(raw, dict) and isinstance(raw.get("models"), dict):
        for anom in raw["models"].get("anomalies") or []:
            if (
                isinstance(anom, dict)
                and anom.get("issue") == "incomplete_no_transformer_weights"
                and isinstance(anom.get("relpath"), str)
                and anom["relpath"].strip()
            ):
                incomplete_prefixes.append(anom["relpath"].strip().strip("/").casefold())

    def _is_incomplete(val: str, bucket: str = "") -> bool:
        norm = val.strip().strip("/").casefold()
        full = f"{bucket}/{norm}" if bucket and not norm.startswith(f"{bucket}/") else norm
        return any(
            norm == pref or norm.startswith(pref + "/") or full == pref or full.startswith(pref + "/")
            for pref in incomplete_prefixes
        )

    def _walk(obj: Any, bucket: str = "") -> None:
        if isinstance(obj, str):
            if _is_incomplete(obj, bucket):
                return
            base = Path(obj).name.casefold()
            if base:
                names.add(base)
        elif isinstance(obj, list):
            for item in obj:
                _walk(item, bucket)
        elif isinstance(obj, dict):
            if obj.get("status") not in (None, "ok") or obj.get("bytes") == 0:
                return
            for fk in ("relpath", "name", "filename", "path"):
                val = obj.get(fk)
                if isinstance(val, str) and not _is_incomplete(val, bucket):
                    base = Path(val).name.casefold()
                    if base:
                        names.add(base)
            buckets = obj.get("buckets")
            if isinstance(buckets, dict):
                for bname, bitems in buckets.items():
                    _walk(bitems, str(bname))
            for k, v in obj.items():
                if k in (
                    "anomalies",
                    "errors",
                    "warnings",
                    "gpu",
                    "gpu_mutex",
                    "comfyui",
                    "mmfx",
                    "buckets",
                ):
                    continue
                if k in ("models", "files", "items", "artifacts", "checkpoints", "diffusion_models", "loras", "vae", "text_encoders", "upscale", "frame_interpolation", "unlimited_svg", "image", "video"):
                    _walk(v, k if k not in ("models", "files", "items", "artifacts") else bucket)
                elif isinstance(v, (dict, list)):
                    _walk(v, bucket)

    _walk(raw)
    return names


def _is_installed(entry: dict[str, Any], inv_names: set[str] | None) -> bool:
    artifacts = [
        str(a) for a in (entry.get("solapsvs_artifacts") or []) if isinstance(a, str) and a.strip()
    ]
    if not artifacts:
        return False
    if inv_names is None:
        return True
    for art in artifacts:
        base = Path(art).name.casefold()
        if base in inv_names:
            return True
    return False


def _record_github_rate_limit(
    result: dict[str, Any], headers: dict[str, str], github_auth_mode: str
) -> None:
    result["github_auth_mode"] = github_auth_mode
    if headers.get("x-ratelimit-limit") and headers.get("x-ratelimit-remaining"):
        try:
            result["github_rate_limit"] = {
                "limit": int(headers["x-ratelimit-limit"]),
                "remaining": int(headers["x-ratelimit-remaining"]),
            }
        except ValueError:
            pass


def _parse_github_commit_entry(entry: Any) -> tuple[str, Any, str] | None:
    if not isinstance(entry, dict):
        return None
    raw_sha = entry.get("sha")
    sha = raw_sha if isinstance(raw_sha, str) else ""
    commit_obj = entry.get("commit")
    commit_dict = commit_obj if isinstance(commit_obj, dict) else {}
    committer_obj = commit_dict.get("committer")
    committer_dict = committer_obj if isinstance(committer_obj, dict) else {}
    date_val = committer_dict.get("date")
    msg_obj = commit_dict.get("message")
    msg_str = (msg_obj.splitlines()[:1] or [""])[0] if isinstance(msg_obj, str) else ""
    return sha, date_val, msg_str


def _extract_openrouter_image_capabilities(match: dict[str, Any]) -> dict[str, Any]:
    sp = match.get("supported_parameters")
    sp_dict = sp if isinstance(sp, dict) else {}
    res_obj = sp_dict.get("resolution")
    resolutions = (
        list(res_obj.get("values"))
        if isinstance(res_obj, dict) and isinstance(res_obj.get("values"), list)
        else None
    )
    ar_obj = sp_dict.get("aspect_ratio")
    aspect_ratios = (
        list(ar_obj.get("values"))
        if isinstance(ar_obj, dict) and isinstance(ar_obj.get("values"), list)
        else None
    )
    max_refs: int | None = None
    in_mods = match.get("input_modalities")
    if isinstance(in_mods, list):
        for item in in_mods:
            if isinstance(item, dict) and item.get("type") == "image":
                s_in = item.get("supported_inputs")
                if isinstance(s_in, dict) and isinstance(s_in.get("references"), dict):
                    raw_max = s_in["references"].get("max")
                    if isinstance(raw_max, int):
                        max_refs = raw_max
    return {
        "resolutions": resolutions,
        "aspect_ratios": aspect_ratios,
        "max_references": max_refs,
        "parameters": sorted(str(k) for k in sp_dict.keys()),
    }


def _diff_capabilities(
    pinned: dict[str, Any], live: dict[str, Any], label: str
) -> list[str]:
    drifts: list[str] = []
    if not isinstance(pinned, dict) or not pinned:
        return drifts
    if "resolutions" in pinned:
        p_res = pinned["resolutions"]
        l_res = live.get("resolutions")
        if p_res is not None and (not isinstance(l_res, list) or set(p_res) != set(l_res)):
            drifts.append(
                f"{label} resolutions changed from {p_res} to {l_res}."
            )
    if "frame_images" in pinned:
        p_fr = pinned["frame_images"]
        l_fr = live.get("frame_images")
        if p_fr is not None and (not isinstance(l_fr, list) or set(p_fr) != set(l_fr)):
            drifts.append(
                f"{label} supported_frame_images changed from {p_fr} to {l_fr}."
            )
    if "generate_audio" in pinned:
        p_aud = pinned["generate_audio"]
        l_aud = live.get("generate_audio")
        if p_aud is not None and l_aud != p_aud:
            drifts.append(
                f"{label} generate_audio changed from {p_aud} to {l_aud}."
            )
    if "max_references" in pinned:
        p_ref = pinned["max_references"]
        l_ref = live.get("max_references")
        if p_ref is not None and l_ref != p_ref:
            drifts.append(
                f"{label} max_references changed from {p_ref} to {l_ref}."
            )
    if "required_params" in pinned:
        req = pinned["required_params"]
        l_params = set(live.get("parameters") or [])
        if isinstance(req, list):
            missing = [p for p in req if p not in l_params]
            if missing:
                drifts.append(
                    f"{label} missing expected OpenRouter parameters {missing} (live: {sorted(l_params)})."
                )
    return drifts


def _check_source_live(
    source: dict[str, Any],
    *,
    github_token: str | None = None,
    github_auth_mode: str = "unauthenticated",
    fetch_cache: _FetchCache | None = None,
) -> dict[str, Any]:
    """Read-only metadata check for one pinned source. Never executes remote code."""
    kind = source.get("kind")
    result: dict[str, Any] = {
        "kind": kind,
        "label": source.get("label"),
        "url": source.get("url"),
        "status": "unknown",
        "stale": False,
        "warnings": [],
    }

    def _fetch(url: str, *, accept: str, max_bytes: int) -> tuple[int, str, dict[str, str], bytes]:
        if fetch_cache is not None:
            return fetch_cache.get_or_fetch(
                url,
                accept=accept,
                max_bytes=max_bytes,
                timeout=DEFAULT_READ_TIMEOUT,
                github_token=github_token,
            )
        return _http_get(
            url,
            accept=accept,
            max_bytes=max_bytes,
            timeout=DEFAULT_READ_TIMEOUT,
            github_token=github_token,
        )

    try:
        if kind == "github_file":
            repo = _validate_repo(source["repo"])
            path = _validate_github_path(source["path"])
            branch = _validate_branch(source.get("branch") or "main")
            pinned = source["pinned_commit"]
            if not isinstance(pinned, str) or not _SHA40_RE.fullmatch(pinned):
                raise ValueError(f"invalid pinned_commit for {repo}/{path}")
            is_historical = bool(source.get("historical_pin"))
            api_url = (
                f"https://api.github.com/repos/{repo}/commits"
                f"?path={quote(path, safe='/')}&sha={quote(branch, safe='')}&per_page=1"
            )
            if is_historical:
                pin_url = f"https://api.github.com/repos/{repo}/commits/{pinned}"
                pin_status, _, pin_headers, pin_raw = _fetch(
                    pin_url,
                    accept="application/vnd.github+json",
                    max_bytes=MAX_JSON_BYTES,
                )
                _record_github_rate_limit(result, pin_headers, github_auth_mode)
                pin_payload = json.loads(pin_raw.decode("utf-8"))
                if not isinstance(pin_payload, dict) or pin_payload.get("sha") != pinned:
                    result.update(
                        http_status=pin_status,
                        pinned_commit=pinned,
                        pinned_commit_http_status=pin_status,
                        historical_pin=True,
                        status="invalid_metadata",
                        stale=True,
                    )
                    result["warnings"].append(
                        f"Pinned historical commit response for {repo}@{pinned[:12]} did not confirm matching SHA."
                    )
                    return result
                result.update(
                    http_status=pin_status,
                    pinned_commit=pinned,
                    pinned_commit_http_status=pin_status,
                    historical_pin=True,
                )
                try:
                    _, _, head_headers, raw = _fetch(
                        api_url,
                        accept="application/vnd.github+json",
                        max_bytes=MAX_JSON_BYTES,
                    )
                    _record_github_rate_limit(result, head_headers, github_auth_mode)
                    commits = json.loads(raw.decode("utf-8"))
                except (HTTPError, OSError, ValueError):
                    commits = None
                result["status"] = "historical_pin_verified"
                if isinstance(commits, list) and commits:
                    parsed = _parse_github_commit_entry(commits[0])
                    if parsed is not None and _SHA40_RE.fullmatch(parsed[0]):
                        live_sha, live_date, live_msg = parsed
                        result.update(
                            live_commit=live_sha,
                            live_commit_date=live_date,
                            live_commit_summary=live_msg,
                        )
                        if live_sha != pinned:
                            note = source.get("historical_note") or (
                                f"Branch {branch} moved to {live_sha[:12]}; keep historical pin {pinned[:12]} for this version."
                            )
                            result["warnings"].append(note)
                    else:
                        result["warnings"].append(
                            f"Pinned historical commit {pinned[:12]} verified, but {branch} head commit metadata was malformed."
                        )
                elif isinstance(commits, list):
                    note = source.get("historical_note") or (
                        f"Path {repo}/{path} is no longer on {branch}; keep verified historical pin {pinned[:12]}."
                    )
                    result["warnings"].append(note)
                else:
                    result["warnings"].append(
                        f"Pinned historical commit {pinned[:12]} verified, but {branch} head check was unavailable."
                    )
                return result

            status, _, headers, raw = _fetch(
                api_url,
                accept="application/vnd.github+json",
                max_bytes=MAX_JSON_BYTES,
            )
            _record_github_rate_limit(result, headers, github_auth_mode)
            commits = json.loads(raw.decode("utf-8"))
            if not isinstance(commits, list):
                result["http_status"] = status
                result["status"] = "invalid_metadata"
                result["stale"] = True
                result["warnings"].append(
                    f"GitHub commits response for {repo}/{path} on {branch} was not a JSON list."
                )
                return result
            if not commits:
                result["http_status"] = status
                result["status"] = "source_missing"
                result["stale"] = True
                result["warnings"].append(
                    f"GitHub path {repo}/{path} returned no commits on {branch}"
                )
                return result
            parsed = _parse_github_commit_entry(commits[0])
            if parsed is None:
                result["http_status"] = status
                result["status"] = "invalid_metadata"
                result["stale"] = True
                result["warnings"].append(
                    f"GitHub commits response for {repo}/{path} on {branch} contained a non-object commit entry."
                )
                return result
            live_sha, live_date, live_msg = parsed
            result.update(
                http_status=status,
                pinned_commit=pinned,
                live_commit=live_sha,
                live_commit_date=live_date,
                live_commit_summary=live_msg,
                historical_pin=False,
            )
            if not _SHA40_RE.fullmatch(live_sha):
                result["status"] = "invalid_metadata"
                result["stale"] = True
                result["warnings"].append(
                    f"GitHub commits response for {repo}/{path} on {branch} omitted a valid 40-char commit SHA."
                )
            elif live_sha == pinned:
                result["status"] = "up_to_date"
            else:
                result["status"] = "upstream_updated"
                result["stale"] = True
                result["warnings"].append(
                    f"Upstream {repo}/{path} updated from {pinned[:12]} to {live_sha[:12]} ({live_date}); re-inspect official source before drafting prompts."
                )
            return result

        if kind == "openrouter_catalog":
            url = str(source["url"])
            model_id = source["model_id"]
            if not isinstance(model_id, str) or not model_id.strip():
                raise ValueError("missing or non-string openrouter_catalog model_id")
            pinned_slug = source.get("pinned_canonical_slug")
            if not isinstance(pinned_slug, str) or not pinned_slug.strip():
                raise ValueError(
                    f"missing or empty pinned_canonical_slug for {model_id}"
                )
            pinned_slug = pinned_slug.strip()
            status, final_url, _, raw = _fetch(
                url, accept="application/json", max_bytes=MAX_JSON_BYTES
            )
            payload = json.loads(raw.decode("utf-8"))
            if isinstance(payload, dict):
                raw_items = payload.get("data")
                if not isinstance(raw_items, list):
                    result.update(
                        http_status=status,
                        final_url=final_url,
                        model_id=model_id,
                        status="invalid_metadata",
                        stale=True,
                    )
                    result["warnings"].append(
                        f"OpenRouter catalog payload for {model_id} lacked a list 'data' field."
                    )
                    return result
                items = raw_items
            elif isinstance(payload, list):
                items = payload
            else:
                result.update(
                    http_status=status,
                    final_url=final_url,
                    model_id=model_id,
                    status="invalid_metadata",
                    stale=True,
                )
                result["warnings"].append(
                    f"OpenRouter catalog returned non-object/non-list JSON payload for {model_id}."
                )
                return result
            match = next(
                (it for it in items if isinstance(it, dict) and it.get("id") == model_id),
                None,
            )
            result.update(http_status=status, final_url=final_url, model_id=model_id)
            if match is None:
                result["status"] = "source_missing"
                result["stale"] = True
                result["warnings"].append(
                    f"OpenRouter catalog no longer lists {model_id}; verify availability before drafting prompts."
                )
                return result
            live_slug = match.get("canonical_slug")
            live_caps = {
                "resolutions": match.get("supported_resolutions"),
                "frame_images": match.get("supported_frame_images"),
                "generate_audio": match.get("generate_audio"),
                "durations": match.get("supported_durations"),
            }
            result.update(
                pinned_canonical_slug=pinned_slug,
                live_canonical_slug=live_slug,
                live_resolutions=live_caps["resolutions"],
                live_frame_images=live_caps["frame_images"],
                live_generate_audio=live_caps["generate_audio"],
            )
            if not isinstance(live_slug, str) or not live_slug.strip():
                result["status"] = "invalid_metadata"
                result["stale"] = True
                result["warnings"].append(
                    f"OpenRouter catalog entry for {model_id} omitted a valid canonical_slug."
                )
                return result
            cap_drifts = _diff_capabilities(
                source.get("pinned_capabilities") or {}, live_caps, model_id
            )
            if live_slug.strip() != pinned_slug:
                result["status"] = "upstream_updated"
                result["stale"] = True
                result["warnings"].append(
                    f"OpenRouter canonical slug for {model_id} changed from {pinned_slug} to {live_slug.strip()}; re-verify capabilities before drafting prompts."
                )
                result["warnings"].extend(cap_drifts)
            elif cap_drifts:
                result["status"] = "upstream_updated"
                result["stale"] = True
                result["warnings"].extend(cap_drifts)
            else:
                result["status"] = "up_to_date"
            return result

        if kind == "openrouter_image_catalog":
            url = str(source["url"])
            model_id = source["model_id"]
            if not isinstance(model_id, str) or not model_id.strip():
                raise ValueError("missing or non-string openrouter_image_catalog model_id")
            pinned_created = source.get("pinned_created")
            if not isinstance(pinned_created, int) or isinstance(pinned_created, bool) or pinned_created <= 0:
                raise ValueError(f"missing or invalid pinned_created for {model_id}")
            status, final_url, _, raw = _fetch(
                url, accept="application/json", max_bytes=MAX_JSON_BYTES
            )
            payload = json.loads(raw.decode("utf-8"))
            if isinstance(payload, dict):
                raw_items = payload.get("data")
                if not isinstance(raw_items, list):
                    result.update(
                        http_status=status,
                        final_url=final_url,
                        model_id=model_id,
                        status="invalid_metadata",
                        stale=True,
                    )
                    result["warnings"].append(
                        f"OpenRouter image catalog payload for {model_id} lacked a list 'data' field."
                    )
                    return result
                items = raw_items
            elif isinstance(payload, list):
                items = payload
            else:
                result.update(
                    http_status=status,
                    final_url=final_url,
                    model_id=model_id,
                    status="invalid_metadata",
                    stale=True,
                )
                result["warnings"].append(
                    f"OpenRouter image catalog returned invalid JSON payload for {model_id}."
                )
                return result
            match = next(
                (it for it in items if isinstance(it, dict) and it.get("id") == model_id),
                None,
            )
            result.update(http_status=status, final_url=final_url, model_id=model_id)
            if match is None:
                result["status"] = "source_missing"
                result["stale"] = True
                result["warnings"].append(
                    f"OpenRouter image catalog no longer lists {model_id}; verify availability before drafting prompts."
                )
                return result
            live_created = match.get("created")
            live_caps = _extract_openrouter_image_capabilities(match)
            result.update(
                pinned_created=pinned_created,
                live_created=live_created,
                live_resolutions=live_caps["resolutions"],
                live_max_references=live_caps["max_references"],
                live_parameters=live_caps["parameters"],
            )
            if not isinstance(live_created, int) or isinstance(live_created, bool) or live_created <= 0:
                result["status"] = "invalid_metadata"
                result["stale"] = True
                result["warnings"].append(
                    f"OpenRouter image catalog entry for {model_id} omitted a valid integer 'created' timestamp."
                )
                return result
            cap_drifts = _diff_capabilities(
                source.get("pinned_capabilities") or {}, live_caps, model_id
            )
            if live_created != pinned_created:
                result["status"] = "upstream_updated"
                result["stale"] = True
                result["warnings"].append(
                    f"OpenRouter image catalog 'created' for {model_id} changed from {pinned_created} to {live_created}; re-verify capabilities before drafting prompts."
                )
                result["warnings"].extend(cap_drifts)
            elif cap_drifts:
                result["status"] = "upstream_updated"
                result["stale"] = True
                result["warnings"].extend(cap_drifts)
            else:
                result["status"] = "up_to_date"
            return result

        if kind == "hf_repo":
            repo = _validate_repo(source["repo"])
            pinned = source["pinned_sha"]
            if not isinstance(pinned, str) or not _SHA40_RE.fullmatch(pinned):
                raise ValueError(f"invalid pinned_sha for {repo}")
            api_url = f"https://huggingface.co/api/models/{repo}"
            status, _, _, raw = _fetch(
                api_url, accept="application/json", max_bytes=MAX_JSON_BYTES
            )
            payload = json.loads(raw.decode("utf-8"))
            if not isinstance(payload, dict):
                result.update(
                    http_status=status,
                    pinned_sha=pinned,
                    status="invalid_metadata",
                    stale=True,
                )
                result["warnings"].append(
                    f"Hugging Face metadata for {repo} returned non-object JSON payload."
                )
                return result
            raw_sha = payload.get("sha")
            live_sha = raw_sha if isinstance(raw_sha, str) else ""
            card = (
                payload.get("cardData")
                if isinstance(payload.get("cardData"), dict)
                else {}
            )
            result.update(
                http_status=status,
                pinned_sha=pinned,
                live_sha=live_sha,
                live_last_modified=payload.get("lastModified"),
                live_gated=payload.get("gated"),
                live_license=card.get("license"),
                live_license_name=card.get("license_name"),
            )
            if not _SHA40_RE.fullmatch(live_sha):
                result["status"] = "invalid_metadata"
                result["stale"] = True
                result["warnings"].append(
                    f"Hugging Face metadata for {repo} omitted a 40-char commit SHA."
                )
            elif live_sha == pinned:
                result["status"] = "up_to_date"
            else:
                result["status"] = "upstream_updated"
                result["stale"] = True
                result["warnings"].append(
                    f"Hugging Face repo {repo} updated from {pinned[:12]} to {live_sha[:12]}; re-inspect model card and license before drafting prompts."
                )
            return result

        if kind == "official_doc":
            url = str(source["url"])
            status, final_url, headers, raw = _fetch(
                url,
                accept="text/markdown, text/plain, text/html;q=0.8",
                max_bytes=MAX_DOC_BYTES,
            )
            text = raw.decode("utf-8", errors="replace")
            text_cf = text.casefold()
            missing_tokens = [
                tok
                for tok in source.get("expected_tokens") or []
                if tok.casefold() not in text_cf
            ]
            triggered_unexpected = [
                tok
                for tok in source.get("unexpected_tokens") or []
                if tok.casefold() in text_cf
            ]
            live_hash = hashlib.sha256(raw).hexdigest()
            pinned_hash = source.get("pinned_content_sha256")
            hash_changed = bool(
                isinstance(pinned_hash, str)
                and pinned_hash.strip()
                and live_hash != pinned_hash.strip().casefold()
            )
            result.update(
                http_status=status,
                final_url=final_url,
                last_modified=headers.get("last-modified"),
                etag=headers.get("etag"),
                content_sha256=live_hash,
                missing_tokens=missing_tokens,
                triggered_unexpected=triggered_unexpected,
            )
            if missing_tokens or triggered_unexpected or hash_changed:
                result["status"] = "doc_changed"
                result["stale"] = True
                if missing_tokens:
                    result["warnings"].append(
                        f"Official doc {final_url} is missing expected version markers {missing_tokens}; re-verify before drafting prompts."
                    )
                if triggered_unexpected:
                    result["warnings"].append(
                        f"Official doc {final_url} triggered deprecation/change markers {triggered_unexpected}."
                    )
                if hash_changed:
                    result["warnings"].append(
                        f"Official doc {final_url} content SHA-256 changed from {str(pinned_hash)[:12]} to {live_hash[:12]}."
                    )
            else:
                result["status"] = "up_to_date"
            return result

        result["status"] = "unsupported_source_kind"
        result["stale"] = True
        result["warnings"].append(f"Unsupported source kind: {kind}")
        return result
    except HTTPError as exc:
        result["http_status"] = exc.code
        if exc.code == 404:
            result["status"] = "source_missing"
            result["stale"] = True
            result["warnings"].append(
                f"Primary source returned HTTP 404 ({source.get('url')}); guide may have moved or been retired."
            )
        elif exc.code in (403, 429):
            result["status"] = "rate_limited"
            result["warnings"].append(
                f"Live update check rate-limited (HTTP {exc.code}) for {source.get('label')}; upstream freshness unverified."
            )
        else:
            result["status"] = "check_failed"
            result["warnings"].append(
                f"Live update check failed (HTTP {exc.code}) for {source.get('label')}."
            )
        return result
    except (ValueError, KeyError) as exc:
        result["status"] = "invalid_metadata"
        result["stale"] = True
        safe_exc = _redact_secrets(str(exc), github_token)
        result["warnings"].append(
            f"Invalid primary source metadata for {source.get('label')} ({type(exc).__name__}: {safe_exc})."
        )
        return result
    except OSError as exc:
        result["status"] = "check_failed"
        safe_exc = _redact_secrets(str(exc), github_token)
        result["warnings"].append(
            f"Live update check unavailable for {source.get('label')} ({type(exc).__name__}: {safe_exc})."
        )
        return result


def _index_registry(
    registry: dict[str, Any],
) -> tuple[
    dict[str, dict[str, Any]],
    dict[str, dict[str, Any]],
    dict[str, dict[str, Any]],
]:
    by_canonical: dict[str, dict[str, Any]] = {}
    by_alias: dict[str, dict[str, Any]] = {}
    by_folded: dict[str, dict[str, Any]] = {}
    for entry in registry.get("models", []):
        cid = entry["canonical_id"]
        by_canonical[cid] = entry
        raw_keys = {
            cid,
            entry.get("display_name", ""),
            *(entry.get("aliases") or []),
            *((entry.get("vendor_ids") or {}).values()),
        }
        for raw_key in raw_keys:
            if not isinstance(raw_key, str) or not raw_key.strip():
                continue
            key = _normalize_key(raw_key)
            if key in by_alias and by_alias[key]["canonical_id"] != cid:
                raise ValueError(
                    f"ambiguous registry alias {key!r} maps to both {by_alias[key]['canonical_id']} and {cid}"
                )
            by_alias[key] = entry
            fkey = _fold_key(raw_key)
            if fkey:
                if fkey in by_folded and by_folded[fkey]["canonical_id"] != cid:
                    raise ValueError(
                        f"ambiguous separator-folded alias {fkey!r} maps to both {by_folded[fkey]['canonical_id']} and {cid}"
                    )
                by_folded[fkey] = entry
    return by_canonical, by_alias, by_folded


def _match_deprecated_pattern(
    query_norm: str, registry: dict[str, Any]
) -> dict[str, str] | None:
    patterns = list(registry.get("deprecated_patterns") or []) + list(
        _DEFAULT_DEPRECATED_PATTERNS
    )
    for item in patterns:
        pat = item.get("pattern")
        if not isinstance(pat, str) or not pat:
            continue
        if re.fullmatch(pat, query_norm, flags=re.IGNORECASE):
            return item
    return None


def _related_family_entries(
    query_norm: str, registry: dict[str, Any], *, limit: int = 5
) -> list[dict[str, str]]:
    tokens = [
        t
        for t in re.split(r"[^a-z0-9]+", query_norm)
        if len(t) >= 3 and t not in _RELATED_STOPWORDS
    ]
    if not tokens:
        return []
    scored: list[tuple[int, dict[str, str]]] = []
    for entry in registry.get("models", []):
        hay_tokens = set(
            re.split(
                r"[^a-z0-9]+",
                " ".join(
                    [
                        entry["canonical_id"],
                        entry.get("display_name", ""),
                        entry.get("family", ""),
                        *entry.get("aliases", []),
                    ]
                ).casefold(),
            )
        )
        overlap = sum(
            1
            for tok in tokens
            if tok in hay_tokens or any(tok in ht for ht in hay_tokens if len(ht) >= 3)
        )
        if overlap > 0:
            scored.append(
                (
                    overlap,
                    {
                        "canonical_id": entry["canonical_id"],
                        "display_name": entry.get("display_name", entry["canonical_id"]),
                        "status": entry.get("status", "unknown"),
                    },
                )
            )
    scored.sort(key=lambda pair: (-pair[0], pair[1]["canonical_id"]))
    return [row for _, row in scored[:limit]]


def _merge_compact_sources(
    sources: list[dict[str, Any]], source_checks: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    for idx, src in enumerate(sources):
        chk = source_checks[idx] if idx < len(source_checks) else {}
        status = chk.get("status", "not_queried")
        is_clean = status in ("up_to_date", "historical_pin_verified")
        row: dict[str, Any] = {
            "kind": src.get("kind"),
            "label": src.get("label"),
            "url": src.get("url"),
            "status": status,
        }
        if chk.get("stale"):
            row["stale"] = True
        for key in (
            "pinned_commit",
            "pinned_sha",
            "pinned_canonical_slug",
            "pinned_created",
            "historical_pin",
        ):
            if key in src and src[key] not in (None, False):
                row[key] = src[key]
        if not is_clean:
            for key in (
                "http_status",
                "live_commit",
                "live_sha",
                "live_canonical_slug",
                "live_created",
                "missing_tokens",
                "triggered_unexpected",
            ):
                val = chk.get(key)
                if val not in (None, [], {}):
                    row[key] = val
        elif status == "historical_pin_verified" and chk.get("live_commit"):
            row["live_commit"] = chk["live_commit"]
        if chk.get("warnings"):
            row["warnings"] = chk["warnings"]
        merged.append(row)
    return merged


def _run_source_checks(
    sources: list[dict[str, Any]],
    *,
    offline: bool,
    use_gh_cli: bool,
    fetch_cache: _FetchCache | None = None,
) -> tuple[str, str, bool, list[dict[str, Any]], list[str]]:
    """Run live or offline checks for a list of source dicts."""
    warnings: list[str] = []
    source_checks: list[dict[str, Any]] = []
    pin_drift = False
    gh_token: str | None = None
    gh_auth_mode = "not_used"
    if not offline and any(src.get("kind") == "github_file" for src in sources):
        gh_token, gh_auth_mode = _get_github_token(use_gh_cli=use_gh_cli)
    if not sources:
        return (
            "offline" if offline else "not_queried",
            "no_sources",
            True,
            [],
            ["No primary sources listed in registry entry; cannot verify upstream freshness."],
        )
    if offline:
        warnings.append(
            "Offline mode: upstream guide updates were not checked. Use pinned local rules with caution and re-verify online before production adoption."
        )
        for src in sources:
            source_checks.append(
                {
                    "kind": src.get("kind"),
                    "label": src.get("label"),
                    "url": src.get("url"),
                    "status": "skipped_offline",
                    "stale": False,
                    "warnings": [],
                }
            )
        return "offline", "unverified_offline", False, source_checks, warnings

    with ThreadPoolExecutor(max_workers=min(4, max(1, len(sources)))) as pool:
        source_checks = list(
            pool.map(
                lambda s: _check_source_live(
                    s,
                    github_token=gh_token,
                    github_auth_mode=gh_auth_mode,
                    fetch_cache=fetch_cache,
                ),
                sources,
            )
        )
    for chk in source_checks:
        warnings.extend(chk.get("warnings") or [])
        if chk.get("stale"):
            pin_drift = True
    statuses = {chk["status"] for chk in source_checks}
    ok_states = {"up_to_date", "historical_pin_verified"}
    failed_states = {"check_failed", "rate_limited"}
    drift_states = {
        "upstream_updated",
        "doc_changed",
        "source_missing",
        "invalid_metadata",
        "unsupported_source_kind",
    }
    if statuses and statuses <= failed_states:
        network_status = "offline"
        update_status = "unverified_network_error"
        warnings.append("No live primary source responded; upstream freshness is unverified.")
    elif statuses & drift_states:
        network_status = "partial" if (statuses & failed_states) else "live"
        if "source_missing" in statuses:
            update_status = "source_missing"
        elif "invalid_metadata" in statuses:
            update_status = "invalid_metadata"
        else:
            update_status = "upstream_updated"
    elif statuses & failed_states:
        network_status = "partial"
        update_status = "partially_verified"
    elif statuses and statuses <= ok_states:
        network_status = "live"
        update_status = "up_to_date"
    else:
        network_status = "partial"
        update_status = "unverified"
    return network_status, update_status, pin_drift, source_checks, warnings


def lookup_guide(
    model_query: str,
    *,
    registry: dict[str, Any] | None = None,
    registry_path: Path | None = None,
    offline: bool = False,
    privacy: str = "public",
    commercial: bool = True,
    max_age_days: int | None = None,
    now: datetime | None = None,
    use_gh_cli: bool = True,
    verbose: bool = False,
    fetch_cache: _FetchCache | None = None,
    inventory_names: set[str] | None = None,
) -> tuple[dict[str, Any], int]:
    """Resolve one exact model version's pinned prompt guide and verify freshness/policy."""
    reg = registry if registry is not None else load_registry(registry_path)
    checked_now = now or datetime.now(timezone.utc)
    if checked_now.tzinfo is None:
        checked_now = checked_now.replace(tzinfo=timezone.utc)
    age_limit = (
        int(max_age_days)
        if max_age_days is not None
        else int(reg.get("default_max_age_days", 14))
    )
    if age_limit < 0:
        raise ValueError("max_age_days must be non-negative")

    if (
        not isinstance(model_query, str)
        or not model_query.strip()
        or len(model_query.strip()) > MAX_QUERY_LEN
        or "://" in model_query
        or not _SAFE_QUERY_RE.fullmatch(model_query.strip())
    ):
        return (
            {
                "status": "invalid_query",
                "query": None,
                "substituted": False,
                "allowed": False,
                "network_status": "not_queried",
                "warnings": [
                    "Invalid model query: pass only a concise public model ID or versioned alias (no prompts, URLs, newlines, or private text)."
                ],
                "guide": None,
            },
            2,
        )

    query_clean = model_query.strip()
    qnorm = _normalize_key(query_clean)
    qfold = _fold_key(query_clean)
    by_canonical, by_alias, by_folded = _index_registry(reg)
    _suffix_stripped = re.sub(r"(?i)-(comfy|diffusers)$", "", query_clean)
    if _suffix_stripped != query_clean and qnorm not in by_alias and qfold not in by_folded:
        _alt_norm = _normalize_key(_suffix_stripped)
        if _alt_norm in by_alias:
            qnorm = _alt_norm
            qfold = _fold_key(_alt_norm)
        elif _alt_norm + "-diffusers" in by_alias:
            qnorm = _alt_norm + "-diffusers"
            qfold = _fold_key(qnorm)

    ambiguous_exact = {
        _normalize_key(k): v for k, v in (reg.get("ambiguous_families") or {}).items()
    }
    ambiguous_folded = {
        _fold_key(k): v for k, v in (reg.get("ambiguous_families") or {}).items()
    }

    # 1. Regex deprecated family/ID guard BEFORE alias resolution
    dep_hit = _match_deprecated_pattern(qnorm, reg)
    if dep_hit is not None:
        rel_seed = dep_hit.get("related_family") or qnorm
        return (
            {
                "status": "deprecated_model",
                "query": query_clean,
                "substituted": False,
                "allowed": False,
                "network_status": "not_queried",
                "warnings": [dep_hit["message"]],
                "related_versions": _related_family_entries(rel_seed, reg),
                "guide": None,
            },
            2,
        )

    # 2. Ambiguous unversioned family guard BEFORE separator-folded alias resolution
    amb_cids = ambiguous_exact.get(qnorm)
    if amb_cids is None and qnorm not in by_alias:
        amb_cids = ambiguous_folded.get(qfold)
    if amb_cids is not None:
        candidates = [
            {
                "canonical_id": cid,
                "display_name": by_canonical[cid]["display_name"],
                "status": by_canonical[cid]["status"],
                "deployment": by_canonical[cid]["deployment"],
                "license_class": by_canonical[cid]["license_class"],
            }
            for cid in amb_cids
            if cid in by_canonical
        ]
        return (
            {
                "status": "ambiguous_version",
                "query": query_clean,
                "substituted": False,
                "allowed": False,
                "network_status": "not_queried",
                "warnings": [
                    f"Ambiguous unversioned model family '{query_clean}'. Specify an exact model ID or versioned alias; refusing to guess across versions."
                ],
                "candidates": candidates,
                "guide": None,
            },
            2,
        )

    entry = by_alias.get(qnorm) or by_folded.get(qfold)
    if entry is None:
        return (
            {
                "status": "unknown_model",
                "query": query_clean,
                "substituted": False,
                "allowed": False,
                "network_status": "not_queried",
                "warnings": [
                    f"Unconfirmed or unindexed model version '{query_clean}'. Do not substitute another version's prompt guide; verify official primary docs and exact vendor IDs first."
                ],
                "related_versions": _related_family_entries(qnorm, reg),
                "guide": None,
            },
            2,
        )

    warnings: list[str] = []
    policy_violations: list[str] = []

    # 3. Deprecation check (never silently substitute)
    if entry.get("status") == "deprecated":
        warnings.append(
            entry.get("deprecation_note")
            or f"Model {entry['canonical_id']} is deprecated/shut down."
        )
        return (
            {
                "status": "deprecated_model",
                "query": query_clean,
                "canonical_id": entry["canonical_id"],
                "display_name": entry["display_name"],
                "tasks": entry.get("tasks", []),
                "substituted": False,
                "allowed": False,
                "network_status": "not_queried",
                "warnings": warnings,
                "do_not_confuse_with": entry.get("do_not_confuse_with", []),
                "sources": entry.get("sources", []),
                "guide": None,
            },
            2,
        )

    # 4. Privacy & commercial-use guardrails (before making any live network call)
    if privacy == "private" and entry.get("privacy_class") != "local_private_safe":
        policy_violations.append(
            f"Privacy block: '{entry['canonical_id']}' is {entry.get('deployment')} (external API). Private/unreleased studio IP must stay 100% local open-weight; refusing automatic model substitution."
        )
    if commercial and entry.get("commercial_status") == "blocked_non_commercial":
        policy_violations.append(
            f"Commercial license block: '{entry['canonical_id']}' is non-commercial ({entry.get('license_note', 'restricted license')}). Do not use for commercial work without separate license clearance; refusing automatic model substitution."
        )
    if policy_violations:
        return (
            {
                "status": "blocked_policy",
                "query": query_clean,
                "canonical_id": entry["canonical_id"],
                "display_name": entry["display_name"],
                "deployment": entry.get("deployment"),
                "execution_host": _execution_host_for(entry, privacy=privacy),
                "license_class": entry.get("license_class"),
                "commercial_status": entry.get("commercial_status"),
                "license_note": entry.get("license_note"),
                "tasks": entry.get("tasks", []),
                "substituted": False,
                "allowed": False,
                "network_status": "not_queried",
                "policy_violations": policy_violations,
                "warnings": policy_violations,
                "do_not_confuse_with": entry.get("do_not_confuse_with", []),
                "guide": None,
            },
            3,
        )

    if commercial and entry.get("commercial_status") == "review_required":
        warnings.append(
            "Commercial license review required: "
            + str(
                entry.get("license_note")
                or "verify primary license text before commercial release."
            )
        )
    if entry.get("status") == "legacy":
        warnings.append(
            f"Model '{entry['canonical_id']}' is marked legacy by the vendor; confirm version intent before drafting prompts."
        )

    # 5. Live read-only upstream freshness check (or fail-closed offline flag)
    sources = list(entry.get("sources") or [])
    network_status, update_status, pin_drift, source_checks, src_warnings = (
        _run_source_checks(
            sources,
            offline=offline,
            use_gh_cli=use_gh_cli,
            fetch_cache=fetch_cache,
        )
    )
    warnings.extend(src_warnings)

    # 6. Timestamp, live_pin_verified, stale, and review_due mechanics
    verified_raw = entry.get("verified_at") or reg.get("verified_at")
    verified_dt = _parse_iso(verified_raw)
    review_cadence = int(
        entry.get("review_cadence_days")
        or reg.get("default_review_cadence_days", DEFAULT_REVIEW_CADENCE_DAYS)
    )
    age_days: float | None = None
    invalid_timestamp = False
    review_due = False
    if verified_dt is None:
        invalid_timestamp = True
        warnings.append("Pinned guide timestamp missing or invalid; re-verify primary sources.")
    else:
        delta = checked_now - verified_dt
        if delta < timedelta(0):
            invalid_timestamp = True
            warnings.append(
                f"Pinned guide timestamp ({verified_raw}) is in the future relative to current clock; treat as stale."
            )
        else:
            age_days = round(delta.total_seconds() / 86400.0, 2)
            if delta > timedelta(days=review_cadence):
                review_due = True
                warnings.append(
                    f"Periodic human review due ({age_days:.1f}d > {review_cadence}d cadence, verified {verified_raw}); upstream pins still checked live."
                )

    live_pin_verified = (
        network_status == "live"
        and update_status == "up_to_date"
        and not pin_drift
        and not invalid_timestamp
    )
    offline_age_stale = (
        not live_pin_verified
        and age_days is not None
        and age_days > float(age_limit)
    )
    if offline_age_stale:
        warnings.append(
            f"Pinned guide is stale while offline/unverified ({age_days:.1f}d old > {age_limit}d cap, verified {verified_raw}); re-verify primary sources online before trusting cached rules."
        )

    stale = bool(invalid_timestamp or pin_drift or offline_age_stale)
    freshness_verified = bool(live_pin_verified and not stale)

    vendor_ids, omitted_hosted_ids = _filter_vendor_ids(entry, privacy=privacy)
    if omitted_hosted_ids:
        warnings.append(
            f"Privacy filter: omitted external hosted API vendor_ids {omitted_hosted_ids} for private IP; execute strictly locally on solapsvs (Tailscale, 32 GB RTX 5090)."
        )

    warnings = list(dict.fromkeys(warnings))
    guide_block: dict[str, Any] = {
        "prompt_rules": entry.get("prompt_rules", []),
        "do_not_confuse_with": entry.get("do_not_confuse_with", []),
        "unknowns": entry.get("unknowns", []),
    }
    for opt_key in ("prompt_syntax", "parameters", "runtime_pitfalls", "vram_receipts"):
        if opt_key in entry and entry[opt_key] is not None:
            guide_block[opt_key] = entry[opt_key]
    if verbose:
        guide_block["sources"] = sources

    payload: dict[str, Any] = {
        "status": "ok",
        "query": query_clean,
        "canonical_id": entry["canonical_id"],
        "display_name": entry["display_name"],
        "family": entry["family"],
        "version": entry["version"],
        "model_status": entry["status"],
        "tasks": entry.get("tasks", []),
        "deployment": entry["deployment"],
        "execution_host": _execution_host_for(entry, privacy=privacy),
        "privacy_class": entry["privacy_class"],
        "license_class": entry["license_class"],
        "commercial_status": entry["commercial_status"],
        "vendor_ids": vendor_ids,
        "solapsvs_artifacts": entry.get("solapsvs_artifacts", []),
        "installed_on_solapsvs": _is_installed(entry, inventory_names),
        "checked_at": checked_now.isoformat(),
        "verified_at": verified_raw,
        "age_days": age_days,
        "max_age_days": age_limit,
        "review_cadence_days": review_cadence,
        "live_pin_verified": live_pin_verified,
        "review_due": review_due,
        "stale": stale,
        "freshness_verified": freshness_verified,
        "network_status": network_status,
        "update_status": update_status,
        "substituted": False,
        "allowed": True,
        "authority": reg.get("authority"),
        "warnings": warnings,
        "guide": guide_block,
        "sources": _merge_compact_sources(sources, source_checks),
    }
    if entry.get("license_note"):
        payload["license_note"] = entry["license_note"]
    if entry.get("upstream_repo"):
        payload["upstream_repo"] = entry["upstream_repo"]
    if verbose:
        payload["source_checks"] = source_checks
    return payload, 0


def lookup_models_batch(
    queries: list[str],
    *,
    registry: dict[str, Any] | None = None,
    registry_path: Path | None = None,
    offline: bool = False,
    privacy: str = "public",
    commercial: bool = True,
    max_age_days: int | None = None,
    now: datetime | None = None,
    use_gh_cli: bool = True,
    verbose: bool = False,
    fail_on_stale: bool = False,
    inventory_names: set[str] | None = None,
    use_disk_cache: bool = False,
) -> tuple[dict[str, Any], int]:
    """Batch lookup 1+ model queries in parallel while deduplicating shared HTTP requests."""
    reg = registry if registry is not None else load_registry(registry_path)
    cache = _FetchCache(use_disk_cache=use_disk_cache)

    def _one(q: str) -> tuple[dict[str, Any], int]:
        res, rc = lookup_guide(
            q,
            registry=reg,
            offline=offline,
            privacy=privacy,
            commercial=commercial,
            max_age_days=max_age_days,
            now=now,
            use_gh_cli=use_gh_cli,
            verbose=verbose,
            fetch_cache=cache,
            inventory_names=inventory_names,
        )
        if rc == 0 and fail_on_stale and (res.get("stale") or not res.get("freshness_verified")):
            rc = 4
        res["exit_code"] = rc
        return res, rc

    if len(queries) <= 1:
        pairs = [_one(q) for q in queries]
    else:
        with ThreadPoolExecutor(max_workers=min(8, len(queries))) as pool:
            pairs = list(pool.map(_one, queries))
    results = [p[0] for p in pairs]
    worst_rc = max((p[1] for p in pairs), default=0)
    ok_count = sum(1 for r in results if r.get("exit_code") == 0)
    overall = "ok" if ok_count == len(results) else ("partial" if ok_count > 0 else "failed")
    return (
        {
            "status": overall,
            "count": len(results),
            "ok_count": ok_count,
            "results": results,
        },
        worst_rc,
    )


def _resolve_compiled_dir(compiled_dir: Path | None = None) -> Path | None:
    """Pick the newer valid compiled directory (user cache overlay vs vendored baseline)."""
    if compiled_dir is not None:
        return compiled_dir if (compiled_dir / "_model_policy_index.json").is_file() else None
    best: tuple[int, Path] | None = None
    for cand in (_COMPILED_CACHE_DIR, SKILL_ROOT / "compiled"):
        idx_path = cand / "_model_policy_index.json"
        if not idx_path.is_file():
            continue
        try:
            idx = json.loads(idx_path.read_text(encoding="utf-8"))
            epoch = int(idx.get("compiled_epoch") or 0)
        except (OSError, ValueError, TypeError):
            continue
        if best is None or epoch > best[0]:
            best = (epoch, cand)
    return best[1] if best is not None else None


def lookup_guide_compiled(
    model_query: str,
    *,
    compiled_dir: Path | None = None,
    privacy: str = "public",
    commercial: bool = True,
    now: datetime | None = None,
) -> tuple[dict[str, Any], int] | None:
    """Fast fail-closed policy-gated lookup against compiled _model_policy_index.json + guides/."""
    cdir = _resolve_compiled_dir(compiled_dir)
    if cdir is None:
        return None
    try:
        idx = json.loads((cdir / "_model_policy_index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(idx, dict) or not isinstance(idx.get("models"), dict):
        return None

    checked_now = now or datetime.now(timezone.utc)
    if checked_now.tzinfo is None:
        checked_now = checked_now.replace(tzinfo=timezone.utc)

    # Gate 0: safe query validation
    if (
        not isinstance(model_query, str)
        or not model_query.strip()
        or len(model_query.strip()) > MAX_QUERY_LEN
        or "://" in model_query
        or not _SAFE_QUERY_RE.fullmatch(model_query.strip())
    ):
        return (
            {
                "status": "invalid_query",
                "query": None,
                "substituted": False,
                "allowed": False,
                "network_status": "compiled_cache",
                "warnings": [
                    "Invalid model query: pass only a concise public model ID or versioned alias (no prompts, URLs, newlines, or private text)."
                ],
                "guide": None,
            },
            2,
        )

    query_clean = model_query.strip()
    qnorm = _normalize_key(query_clean)
    qfold = _fold_key(query_clean)
    models_map: dict[str, dict[str, Any]] = idx["models"]
    aliases_map: dict[str, str] = idx.get("aliases") or {}
    folded_map: dict[str, str] = idx.get("folded_aliases") or {}

    # Gate 1: deprecated regex patterns
    for pat_entry in idx.get("deprecated_patterns") or _DEFAULT_DEPRECATED_PATTERNS:
        pat = pat_entry.get("pattern")
        if pat and re.match(pat, qnorm, flags=re.IGNORECASE):
            return (
                {
                    "status": "deprecated_model",
                    "query": query_clean,
                    "substituted": False,
                    "allowed": False,
                    "network_status": "compiled_cache",
                    "warnings": [pat_entry["message"]],
                    "guide": None,
                },
                2,
            )

    # Gate 2: ambiguous unversioned families
    amb_exact = {_normalize_key(k): v for k, v in (idx.get("ambiguous_families") or {}).items()}
    amb_folded = {_fold_key(k): v for k, v in (idx.get("ambiguous_families") or {}).items()}
    amb_cids = amb_exact.get(qnorm)
    if amb_cids is None and qnorm not in aliases_map:
        amb_cids = amb_folded.get(qfold)
    if amb_cids is not None:
        return (
            {
                "status": "ambiguous_version",
                "query": query_clean,
                "substituted": False,
                "allowed": False,
                "network_status": "compiled_cache",
                "warnings": [
                    f"Ambiguous unversioned model family '{query_clean}'. Specify an exact model ID or versioned alias; refusing to guess across versions."
                ],
                "candidates": [
                    {
                        "canonical_id": cid,
                        "display_name": models_map[cid]["display_name"],
                        "status": models_map[cid]["status"],
                        "deployment": models_map[cid]["deployment"],
                        "license_class": models_map[cid]["license_class"],
                    }
                    for cid in amb_cids
                    if cid in models_map
                ],
                "guide": None,
            },
            2,
        )

    # Gate 3: exact or folded alias lookup (unknown -> rc=2)
    cid = aliases_map.get(qnorm) or folded_map.get(qfold)
    meta = models_map.get(cid) if cid else None
    if meta is None or cid is None:
        return (
            {
                "status": "unknown_model",
                "query": query_clean,
                "substituted": False,
                "allowed": False,
                "network_status": "compiled_cache",
                "warnings": [
                    f"Unconfirmed or unindexed model version '{query_clean}'. Do not substitute another version's prompt guide; verify official primary docs and exact vendor IDs first."
                ],
                "guide": None,
            },
            2,
        )

    # Gate 3b: explicit deprecated status -> rc=2
    if meta.get("status") == "deprecated":
        return (
            {
                "status": "deprecated_model",
                "query": query_clean,
                "canonical_id": cid,
                "display_name": meta["display_name"],
                "tasks": meta.get("tasks", []),
                "substituted": False,
                "allowed": False,
                "network_status": "compiled_cache",
                "warnings": [
                    meta.get("deprecation_note")
                    or f"Model {cid} is deprecated/shut down."
                ],
                "do_not_confuse_with": meta.get("do_not_confuse_with", []),
                "guide": None,
            },
            2,
        )

    # Gate 4: privacy & commercial policy guardrails -> rc=3
    policy_violations: list[str] = []
    if privacy == "private" and meta.get("privacy_class") != "local_private_safe":
        policy_violations.append(
            f"Privacy block: '{cid}' is {meta.get('deployment')} (external API). Private/unreleased studio IP must stay 100% local open-weight; refusing automatic model substitution."
        )
    if commercial and meta.get("commercial_status") == "blocked_non_commercial":
        policy_violations.append(
            f"Commercial license block: '{cid}' is non-commercial ({meta.get('license_note', 'restricted license')}). Do not use for commercial work without separate license clearance; refusing automatic model substitution."
        )
    if policy_violations:
        return (
            {
                "status": "blocked_policy",
                "query": query_clean,
                "canonical_id": cid,
                "display_name": meta["display_name"],
                "deployment": meta.get("deployment"),
                "execution_host": _execution_host_for(meta, privacy=privacy),
                "license_class": meta.get("license_class"),
                "commercial_status": meta.get("commercial_status"),
                "license_note": meta.get("license_note"),
                "tasks": meta.get("tasks", []),
                "substituted": False,
                "allowed": False,
                "network_status": "compiled_cache",
                "policy_violations": policy_violations,
                "warnings": policy_violations,
                "do_not_confuse_with": meta.get("do_not_confuse_with", []),
                "guide": None,
            },
            3,
        )

    slug = str(meta.get("slug") or "")
    guide_file = cdir / "guides" / f"{slug}.json"
    if not slug or not guide_file.is_file():
        return None
    try:
        entry = json.loads(guide_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None

    compiled_epoch = int(idx.get("compiled_epoch") or 0)
    max_age_h = int(idx.get("max_age_hours") or 36)
    age_s = int(checked_now.timestamp()) - compiled_epoch
    compiled_stale = compiled_epoch <= 0 or age_s < -300 or age_s > max_age_h * 3600
    warnings: list[str] = []
    if compiled_stale:
        warnings.append(
            f"Compiled guide cache is stale or clock-skewed (age_hours={round(age_s / 3600.0, 1)}, max_age_hours={max_age_h}); re-run with --refresh."
        )
    if commercial and entry.get("commercial_status") == "review_required":
        warnings.append(
            "Commercial license review required: "
            + str(entry.get("license_note") or "verify primary license text before commercial release.")
        )
    if entry.get("status") == "legacy":
        warnings.append(
            f"Model '{cid}' is marked legacy by the vendor; confirm version intent before drafting prompts."
        )
    vendor_ids, omitted_hosted_ids = _filter_vendor_ids(entry, privacy=privacy)
    if omitted_hosted_ids:
        warnings.append(
            f"Privacy filter: omitted external hosted API vendor_ids {omitted_hosted_ids} for private IP; execute strictly locally on solapsvs (Tailscale, 32 GB RTX 5090)."
        )

    guide_block: dict[str, Any] = {
        "prompt_rules": entry.get("prompt_rules", []),
        "do_not_confuse_with": entry.get("do_not_confuse_with", []),
        "unknowns": entry.get("unknowns", []),
    }
    for opt_key in ("prompt_syntax", "parameters", "runtime_pitfalls", "vram_receipts"):
        if opt_key in entry and entry[opt_key] is not None:
            guide_block[opt_key] = entry[opt_key]

    payload: dict[str, Any] = {
        "status": "ok",
        "query": query_clean,
        "canonical_id": cid,
        "display_name": entry["display_name"],
        "family": entry["family"],
        "version": entry["version"],
        "model_status": entry["status"],
        "tasks": entry.get("tasks", []),
        "deployment": entry["deployment"],
        "execution_host": _execution_host_for(entry, privacy=privacy),
        "privacy_class": entry["privacy_class"],
        "license_class": entry["license_class"],
        "commercial_status": entry["commercial_status"],
        "vendor_ids": vendor_ids,
        "solapsvs_artifacts": entry.get("solapsvs_artifacts", []),
        "installed_on_solapsvs": bool(meta.get("installed_on_solapsvs")),
        "checked_at": checked_now.isoformat(),
        "compiled_at": idx.get("compiled_at"),
        "verified_at": entry.get("verified_at") or idx.get("source_verified_at"),
        "live_pin_verified": not compiled_stale and idx.get("network_status") == "live",
        "stale": compiled_stale,
        "freshness_verified": not compiled_stale and idx.get("network_status") == "live",
        "network_status": "compiled_cache",
        "update_status": "compiled_fresh" if not compiled_stale else "compiled_stale",
        "substituted": False,
        "allowed": True,
        "authority": idx.get("authority"),
        "warnings": list(dict.fromkeys(warnings)),
        "guide": guide_block,
        "sources": [
            {k: s.get(k) for k in ("kind", "label", "url", "pinned_commit", "pinned_sha") if s.get(k)}
            for s in (entry.get("sources") or [])
        ],
    }
    if entry.get("license_note"):
        payload["license_note"] = entry["license_note"]
    if entry.get("upstream_repo"):
        payload["upstream_repo"] = entry["upstream_repo"]
    return payload, 0


def check_all_models(
    *,
    registry: dict[str, Any] | None = None,
    registry_path: Path | None = None,
    offline: bool = False,
    max_age_days: int | None = None,
    now: datetime | None = None,
    use_gh_cli: bool = True,
    fail_on_stale: bool = False,
) -> tuple[dict[str, Any], int]:
    """Verify upstream source pins across EVERY model (active, legacy, non-commercial, AND deprecated)."""
    reg = registry if registry is not None else load_registry(registry_path)
    checked_now = now or datetime.now(timezone.utc)
    if checked_now.tzinfo is None:
        checked_now = checked_now.replace(tzinfo=timezone.utc)
    age_limit = (
        int(max_age_days)
        if max_age_days is not None
        else int(reg.get("default_max_age_days", 14))
    )
    cache = _FetchCache()
    models = list(reg.get("models") or [])

    def _verify_one(entry: dict[str, Any]) -> dict[str, Any]:
        sources = list(entry.get("sources") or [])
        net_st, upd_st, pin_drift, checks, warns = _run_source_checks(
            sources,
            offline=offline,
            use_gh_cli=use_gh_cli,
            fetch_cache=cache,
        )
        verified_raw = entry.get("verified_at") or reg.get("verified_at")
        verified_dt = _parse_iso(verified_raw)
        review_cadence = int(
            entry.get("review_cadence_days")
            or reg.get("default_review_cadence_days", DEFAULT_REVIEW_CADENCE_DAYS)
        )
        age_days: float | None = None
        invalid_ts = False
        review_due = False
        if verified_dt is None:
            invalid_ts = True
            warns.append("Missing or invalid verified_at timestamp.")
        else:
            delta = checked_now - verified_dt
            if delta < timedelta(0):
                invalid_ts = True
                warns.append(f"Future verified_at timestamp ({verified_raw}).")
            else:
                age_days = round(delta.total_seconds() / 86400.0, 2)
                if delta > timedelta(days=review_cadence):
                    review_due = True
        live_pin_verified = (
            net_st == "live"
            and upd_st == "up_to_date"
            and not pin_drift
            and not invalid_ts
        )
        offline_stale = (
            not live_pin_verified
            and age_days is not None
            and age_days > float(age_limit)
        )
        stale = bool(invalid_ts or pin_drift or offline_stale)
        fresh = bool(live_pin_verified and not stale)
        return {
            "canonical_id": entry["canonical_id"],
            "model_status": entry.get("status"),
            "deployment": entry.get("deployment"),
            "commercial_status": entry.get("commercial_status"),
            "sources_checked": len(sources),
            "network_status": net_st,
            "update_status": upd_st,
            "live_pin_verified": live_pin_verified,
            "stale": stale,
            "freshness_verified": fresh,
            "review_due": review_due,
            "age_days": age_days,
            "warnings": list(dict.fromkeys(warns)),
            "failed_sources": [
                {
                    "label": c.get("label"),
                    "url": c.get("url"),
                    "status": c.get("status"),
                    "http_status": c.get("http_status"),
                    "warnings": c.get("warnings"),
                }
                for c in checks
                if c.get("status") not in ("up_to_date", "historical_pin_verified")
            ],
        }

    with ThreadPoolExecutor(max_workers=8) as pool:
        rows = list(pool.map(_verify_one, models))

    verified_count = sum(1 for r in rows if r["freshness_verified"])
    stale_count = sum(1 for r in rows if r["stale"])
    unverified_count = sum(1 for r in rows if not r["freshness_verified"])
    review_due_count = sum(1 for r in rows if r["review_due"])
    summary = {
        "status": "ok" if unverified_count == 0 else "drift_or_unverified",
        "checked_at": checked_now.isoformat(),
        "total_models": len(rows),
        "live_verified_count": verified_count,
        "stale_count": stale_count,
        "unverified_count": unverified_count,
        "review_due_count": review_due_count,
        "models": rows,
    }
    rc = 4 if (fail_on_stale and unverified_count > 0) else 0
    return summary, rc


def list_models(
    registry: dict[str, Any],
    *,
    task: str | None = None,
    privacy: str | None = None,
    deployment: str | None = None,
    family: str | None = None,
    installed_only: bool = False,
    compact: bool = False,
    inventory_names: set[str] | None = None,
) -> dict[str, Any]:
    task_cf = task.strip().casefold() if task else None
    family_cf = family.strip().casefold() if family else None
    dep_map = {"local": "local-open-weight", "hosted": "hosted-api"}
    dep_target = dep_map.get((deployment or "").strip().casefold(), (deployment or "").strip().casefold()) or None

    rows: list[dict[str, Any]] = []
    for m in registry.get("models", []):
        m_tasks = [str(t).casefold() for t in (m.get("tasks") or [])]
        if task_cf and task_cf not in m_tasks:
            continue
        if privacy == "private" and m.get("privacy_class") != "local_private_safe":
            continue
        if dep_target and str(m.get("deployment", "")).casefold() != dep_target:
            continue
        if family_cf and str(m.get("family", "")).casefold() != family_cf:
            continue
        installed = _is_installed(m, inventory_names)
        if installed_only and not installed:
            continue
        if compact:
            rows.append(
                {
                    "canonical_id": m["canonical_id"],
                    "status": m["status"],
                    "deployment": m["deployment"],
                    "commercial_status": m["commercial_status"],
                    "tasks": m.get("tasks", []),
                    "installed": installed,
                }
            )
        else:
            rows.append(
                {
                    "canonical_id": m["canonical_id"],
                    "display_name": m["display_name"],
                    "family": m["family"],
                    "version": m["version"],
                    "status": m["status"],
                    "tasks": m.get("tasks", []),
                    "deployment": m["deployment"],
                    "execution_host": _execution_host_for(
                        m, privacy=privacy or "public"
                    ),
                    "privacy_class": m["privacy_class"],
                    "license_class": m["license_class"],
                    "commercial_status": m["commercial_status"],
                    "installed_on_solapsvs": installed,
                }
            )
    return {
        "schema_version": registry.get("schema_version"),
        "verified_at": registry.get("verified_at"),
        "count": len(rows),
        "models": rows,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Targeted, version-specific official prompt guide lookup (read-only)."
    )
    parser.add_argument(
        "--model",
        help="Exact model ID or versioned alias (never pass prompts or private text).",
    )
    parser.add_argument(
        "--models",
        help="Comma-separated list of exact model IDs or aliases for batch lookup (deduplicates HTTP calls).",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="List indexed model versions without network calls.",
    )
    parser.add_argument(
        "--check-all",
        action="store_true",
        help="Verify all indexed models' pinned upstream sources (active, legacy, non-commercial, and deprecated).",
    )
    parser.add_argument(
        "--task",
        help="Filter --list by task (e.g. edit, anime, editorial, photo, product, t2v, i2v, video_edit, upscale, segment, pose).",
    )
    parser.add_argument(
        "--deployment",
        choices=("local", "hosted", "local-open-weight", "hosted-api"),
        help="Filter --list by deployment class.",
    )
    parser.add_argument(
        "--family",
        help="Filter --list by model family.",
    )
    parser.add_argument(
        "--installed",
        action="store_true",
        help="Filter --list to models installed on solapsvs (or matched against --inventory).",
    )
    parser.add_argument(
        "--inventory",
        type=Path,
        default=None,
        help="Optional path to solapsvs-media-probe JSON for live installed artifact matching.",
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--compact",
        action="store_true",
        help="Compact output (default for single/batch lookups; also shrinks --list rows).",
    )
    mode_group.add_argument(
        "--verbose",
        action="store_true",
        help="Include full raw source_checks and guide.sources metadata.",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Do not connect to upstream sources; flag freshness as unverified_offline.",
    )
    parser.add_argument(
        "--privacy",
        choices=("public", "private"),
        default="public",
        help="IP privacy class. 'private' blocks external hosted API models.",
    )
    commercial_group = parser.add_mutually_exclusive_group()
    commercial_group.add_argument(
        "--commercial",
        dest="commercial",
        action="store_true",
        default=True,
        help="Enforce commercial-use license checks (default).",
    )
    commercial_group.add_argument(
        "--non-commercial",
        dest="commercial",
        action="store_false",
        help="Allow non-commercial evaluation models (explicitly flagged).",
    )
    parser.add_argument(
        "--max-age-days",
        type=int,
        default=None,
        help="Maximum pinned-guide offline age in days before flagging stale (default: registry setting).",
    )
    parser.add_argument(
        "--fail-on-stale",
        action="store_true",
        help="Exit non-zero (4) when stale, upstream updated, or freshness is unverified (offline/rate-limited/network error).",
    )
    parser.add_argument(
        "--no-gh-cli",
        action="store_true",
        help="Do not invoke 'gh auth token' for GitHub API quota (use env vars or unauthenticated).",
    )
    parser.add_argument(
        "--registry",
        type=Path,
        default=None,
        help="Path to modular guides directory/_index.json or legacy single prompt-guides.json.",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Bypass compiled guide fast-path and 24h disk pin cache to verify upstream pins live.",
    )
    parser.add_argument(
        "--compiled-dir",
        type=Path,
        default=None,
        help="Optional explicit compiled/ directory for fast policy-gated guide lookups.",
    )
    args = parser.parse_args(argv)
    if args.max_age_days is not None and args.max_age_days < 0:
        parser.error("--max-age-days must be non-negative")

    use_compiled_fast = (
        not args.check_all
        and not args.list
        and not args.offline
        and not args.refresh
        and not args.verbose
        and args.registry is None
        and args.inventory is None
        and args.max_age_days is None
        and urlopen is urllib.request.urlopen
        and (args.compiled_dir is not None or not args.fail_on_stale)
    )
    if use_compiled_fast and (args.models or args.model):
        if args.models:
            queries = [q.strip() for q in args.models.split(",") if q.strip()]
            if not queries:
                parser.error("--models requires at least one model ID or alias")
            compiled_hits = [
                lookup_guide_compiled(
                    q,
                    compiled_dir=args.compiled_dir,
                    privacy=args.privacy,
                    commercial=args.commercial,
                )
                for q in queries
            ]
            if all(h is not None for h in compiled_hits):
                results_c = []
                worst_c = 0
                for hit in compiled_hits:
                    assert hit is not None
                    res_c, rc_c = hit
                    if rc_c == 0 and args.fail_on_stale and (res_c.get("stale") or not res_c.get("freshness_verified")):
                        rc_c = 4
                    res_c["exit_code"] = rc_c
                    results_c.append(res_c)
                    worst_c = max(worst_c, rc_c)
                ok_c = sum(1 for r in results_c if r.get("exit_code") == 0)
                overall_c = "ok" if ok_c == len(results_c) else ("partial" if ok_c > 0 else "failed")
                print(
                    json.dumps(
                        {"status": overall_c, "count": len(results_c), "ok_count": ok_c, "results": results_c},
                        separators=(",", ":") if args.compact else None,
                        indent=None if args.compact else 2,
                    )
                )
                return worst_c
        elif args.model:
            hit = lookup_guide_compiled(
                args.model,
                compiled_dir=args.compiled_dir,
                privacy=args.privacy,
                commercial=args.commercial,
            )
            if hit is not None:
                res_c, rc_c = hit
                if rc_c == 0 and args.fail_on_stale and (res_c.get("stale") or not res_c.get("freshness_verified")):
                    rc_c = 4
                print(
                    json.dumps(
                        res_c,
                        separators=(",", ":") if args.compact else None,
                        indent=None if args.compact else 2,
                    )
                )
                return rc_c

    reg = load_registry(args.registry)
    inv_names = _load_inventory_filenames(args.inventory)

    if args.check_all:
        payload, rc = check_all_models(
            registry=reg,
            offline=args.offline,
            max_age_days=args.max_age_days,
            use_gh_cli=not args.no_gh_cli,
            fail_on_stale=args.fail_on_stale,
        )
        print(json.dumps(payload, indent=None if args.compact else 2))
        return rc

    if args.list:
        listed = list_models(
            reg,
            task=args.task,
            privacy=args.privacy if args.privacy == "private" else None,
            deployment=args.deployment,
            family=args.family,
            installed_only=args.installed,
            compact=args.compact,
            inventory_names=inv_names,
        )
        print(
            json.dumps(
                listed,
                separators=(",", ":") if args.compact else None,
                indent=None if args.compact else 2,
            )
        )
        return 0

    allow_disk_pin_cache = (
        not args.offline
        and not args.refresh
        and not args.fail_on_stale
        and urlopen is urllib.request.urlopen
    )

    if args.models:
        queries = [q.strip() for q in args.models.split(",") if q.strip()]
        if not queries:
            parser.error("--models requires at least one model ID or alias")
        payload, rc = lookup_models_batch(
            queries,
            registry=reg,
            offline=args.offline,
            privacy=args.privacy,
            commercial=args.commercial,
            max_age_days=args.max_age_days,
            use_gh_cli=not args.no_gh_cli,
            verbose=args.verbose,
            fail_on_stale=args.fail_on_stale,
            inventory_names=inv_names,
            use_disk_cache=allow_disk_pin_cache,
        )
        print(
            json.dumps(
                payload,
                separators=(",", ":") if args.compact else None,
                indent=None if args.compact else 2,
            )
        )
        return rc

    if not args.model:
        parser.error("provide --model <id>, --models <csv>, --list, or --check-all")

    payload, rc = lookup_guide(
        args.model,
        registry=reg,
        offline=args.offline,
        privacy=args.privacy,
        commercial=args.commercial,
        max_age_days=args.max_age_days,
        use_gh_cli=not args.no_gh_cli,
        verbose=args.verbose,
        fetch_cache=_FetchCache(use_disk_cache=allow_disk_pin_cache),
        inventory_names=inv_names,
    )
    print(
        json.dumps(
            payload,
            separators=(",", ":") if args.compact else None,
            indent=None if args.compact else 2,
        )
    )
    if rc == 0 and args.fail_on_stale and (
        payload.get("stale") or not payload.get("freshness_verified")
    ):
        return 4
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
