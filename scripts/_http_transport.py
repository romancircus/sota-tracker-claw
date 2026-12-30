"""Shared hardened HTTPS-only IPv4-first transport for sota-tracker-claw tools.

Stdlib-only, Python >= 3.9 compatible. Designed for read-only metadata discovery
and upstream prompt-guide verification across media_candidates.py and prompt_guides.py.
Supports transparent gzip decompression and optional atomic ETag/TTL disk caching.
"""

from __future__ import annotations

import gzip
import hashlib
import http.client
import io
import json
import os
import re
import socket
import ssl
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urljoin, urlparse
from urllib.request import Request

DEFAULT_CONNECT_TIMEOUT: float = 3.0
DEFAULT_TLS_HANDSHAKE_TIMEOUT: float = 8.0
DEFAULT_READ_TIMEOUT: float = 20.0
DEFAULT_MAX_RETRIES: int = 3
DEFAULT_BACKOFF_SECONDS: tuple[float, ...] = (0.5, 1.5)
MAX_DOC_BYTES: int = 1_000_000
MAX_JSON_BYTES: int = 12_000_000
MAX_REDIRECTS: int = 5
DEFAULT_HTTP_CACHE_DIR: Path = Path.home() / ".cache/sota-advisor/http-cache"

_RETRYABLE_HTTP_CODES = frozenset({429, 502, 503, 504})
_TOKEN_RE = re.compile(r"^[\x21-\x7e]+$")
_BEARER_SECRET_RE = re.compile(r"(?i)\bBearer\s+[^\s'\"]+")
_GH_TOKEN_LITERAL_RE = re.compile(r"\b(?:gh[opusr]_|github_pat_)[A-Za-z0-9_]+")
_MAX_AGE_RE = re.compile(r"(?:^|,)\s*max-age\s*=\s*(\d+)", re.IGNORECASE)
_SSL_CONTEXT = ssl.create_default_context()


def validate_url(
    url: str,
    *,
    allowed_hosts: frozenset[str] | set[str] | None = None,
) -> str:
    """Fail-closed HTTPS-only URL validation (no credentials, no non-443 ports)."""
    if (
        not isinstance(url, str)
        or not url
        or any(ord(ch) < 33 or ord(ch) == 127 for ch in url)
    ):
        raise ValueError(f"refusing malformed URL: {url!r}")
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise ValueError(f"refusing non-HTTPS URL: {url}")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(f"refusing URL with embedded credentials: {url}")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"refusing URL with invalid port: {url}") from exc
    if port not in (None, 443):
        raise ValueError(f"refusing non-443 port {port}: {url}")
    host = (parsed.hostname or "").casefold()
    if not host:
        raise ValueError(f"refusing URL without host: {url}")
    if allowed_hosts is not None:
        allowed_cf = {h.casefold() for h in allowed_hosts}
        if host not in allowed_cf:
            raise ValueError(f"refusing untrusted host: {host}")
    return url


def parse_max_age(cache_control: str | None) -> int | None:
    """Extract Cache-Control max-age seconds when present and non-negative."""
    if not cache_control:
        return None
    low = cache_control.casefold()
    if "no-store" in low or "no-cache" in low:
        return 0
    m = _MAX_AGE_RE.search(cache_control)
    if not m:
        return None
    return int(m.group(1))


def _decompress_gzip_bounded(raw: bytes, max_bytes: int, final_url: str) -> bytes:
    """Decompress gzip payload while enforcing a strict upper byte cap."""
    with gzip.GzipFile(fileobj=io.BytesIO(raw), mode="rb") as gz:
        out = gz.read(max_bytes + 1)
    if len(out) > max_bytes:
        raise ValueError(
            f"decompressed response exceeded {max_bytes} byte cap for {final_url}"
        )
    return out


class _IPv4HTTPSConnection(http.client.HTTPSConnection):
    """Prefer IPv4, separate TCP connect from TLS handshake and read timeouts."""

    def __init__(
        self,
        host: str,
        port: int | None = None,
        *,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        tls_handshake_timeout: float = DEFAULT_TLS_HANDSHAKE_TIMEOUT,
        **kwargs: Any,
    ) -> None:
        super().__init__(host, port=port, **kwargs)
        self.connect_timeout = float(connect_timeout)
        self.tls_handshake_timeout = float(tls_handshake_timeout)

    def connect(self) -> None:
        last_err: OSError | None = None
        read_timeout = (
            float(self.timeout)
            if isinstance(self.timeout, (int, float))
            else DEFAULT_READ_TIMEOUT
        )
        tcp_timeout = min(read_timeout, self.connect_timeout)
        tls_timeout = min(read_timeout, self.tls_handshake_timeout)
        for af in (socket.AF_INET, socket.AF_INET6):
            try:
                infos = socket.getaddrinfo(
                    self.host, self.port, af, socket.SOCK_STREAM
                )
            except OSError as exc:
                last_err = exc
                continue
            for family, socktype, proto, _, sockaddr in infos:
                sock = None
                try:
                    sock = socket.socket(family, socktype, proto)
                    sock.settimeout(tcp_timeout)
                    sock.connect(sockaddr)
                    sock.settimeout(tls_timeout)
                    wrapped = self._context.wrap_socket(
                        sock, server_hostname=self.host
                    )
                    wrapped.settimeout(read_timeout)
                    self.sock = wrapped
                    return
                except OSError as exc:
                    last_err = exc
                    if sock is not None:
                        try:
                            sock.close()
                        except OSError:
                            pass
        if last_err is not None:
            raise last_err
        raise OSError(f"unable to resolve {self.host}")


class _IPv4HTTPSHandler(urllib.request.HTTPSHandler):
    """HTTPSHandler that creates _IPv4HTTPSConnection with split timeouts."""

    def __init__(
        self,
        *,
        context: ssl.SSLContext | None = None,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        tls_handshake_timeout: float = DEFAULT_TLS_HANDSHAKE_TIMEOUT,
    ) -> None:
        super().__init__(context=context or _SSL_CONTEXT)
        self._connect_timeout = float(connect_timeout)
        self._tls_handshake_timeout = float(tls_handshake_timeout)

    def https_open(self, req: Request) -> http.client.HTTPResponse:
        def _factory(host: str, **kwargs: Any) -> _IPv4HTTPSConnection:
            return _IPv4HTTPSConnection(
                host,
                connect_timeout=self._connect_timeout,
                tls_handshake_timeout=self._tls_handshake_timeout,
                **kwargs,
            )

        return self.do_open(_factory, req, context=self._context)


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Validate every redirect target and strip Authorization off api.github.com."""

    max_redirections = MAX_REDIRECTS

    def __init__(
        self,
        *,
        allowed_hosts: frozenset[str] | set[str] | None = None,
    ) -> None:
        super().__init__()
        self._allowed_hosts = allowed_hosts

    def redirect_request(
        self,
        req: Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> Request | None:
        resolved = urljoin(req.full_url, newurl)
        try:
            validate_url(resolved, allowed_hosts=self._allowed_hosts)
        except Exception:
            if fp is not None:
                try:
                    fp.close()
                except Exception:
                    pass
            raise
        new_req = super().redirect_request(req, fp, code, msg, headers, resolved)
        if new_req is not None:
            dest_host = (urlparse(resolved).hostname or "").casefold()
            if dest_host != "api.github.com":
                for hdr_dict in (new_req.headers, new_req.unredirected_hdrs):
                    for key in list(hdr_dict.keys()):
                        if key.casefold() == "authorization":
                            del hdr_dict[key]
        return new_req


def build_safe_opener(
    *,
    allowed_hosts: frozenset[str] | set[str] | None = None,
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
    tls_handshake_timeout: float = DEFAULT_TLS_HANDSHAKE_TIMEOUT,
    ssl_context: ssl.SSLContext | None = None,
) -> urllib.request.OpenerDirector:
    """Minimal HTTPS-only opener (no Proxy, HTTP, FTP, File, or Data handlers)."""
    opener = urllib.request.OpenerDirector()
    opener.add_handler(
        _IPv4HTTPSHandler(
            context=ssl_context or _SSL_CONTEXT,
            connect_timeout=connect_timeout,
            tls_handshake_timeout=tls_handshake_timeout,
        )
    )
    opener.add_handler(_SafeRedirectHandler(allowed_hosts=allowed_hosts))
    opener.add_handler(urllib.request.HTTPDefaultErrorHandler())
    opener.add_handler(urllib.request.HTTPErrorProcessor())
    return opener


def redact_secrets(
    text: str,
    extra_secrets: tuple[str, ...] | list[str] | str | None = None,
) -> str:
    """Scrub Bearer tokens, GitHub token literals, and explicit secret values."""
    out = str(text)
    secrets_list: list[str] = []
    if isinstance(extra_secrets, str):
        if extra_secrets:
            secrets_list.append(extra_secrets)
    elif isinstance(extra_secrets, (list, tuple)):
        secrets_list.extend(s for s in extra_secrets if isinstance(s, str) and s)
    for secret in secrets_list:
        out = out.replace(secret, "[REDACTED]")
        escaped = repr(secret)[1:-1]
        if escaped and escaped != secret:
            out = out.replace(escaped, "[REDACTED]")
    out = _BEARER_SECRET_RE.sub("Bearer [REDACTED]", out)
    out = _GH_TOKEN_LITERAL_RE.sub("[REDACTED]", out)
    return out


_redact_secrets = redact_secrets


def get_github_token(
    *,
    use_gh_cli: bool = True,
    timeout: float = 3.0,
) -> tuple[str | None, str]:
    """Resolve an optional read-only GitHub token without exposing or logging it."""
    for env_key in ("GITHUB_TOKEN", "GH_TOKEN"):
        val = (os.environ.get(env_key) or "").strip()
        if val:
            if not _TOKEN_RE.fullmatch(val):
                return None, "unauthenticated"
            return val, "env"
    if not use_gh_cli:
        return None, "unauthenticated"
    try:
        proc = subprocess.run(
            ["gh", "auth", "token", "--hostname", "github.com"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            shell=False,
        )
        tok = (proc.stdout or "").strip()
        if proc.returncode == 0 and tok and _TOKEN_RE.fullmatch(tok):
            return tok, "gh_cli"
    except (OSError, subprocess.SubprocessError):
        pass
    return None, "unauthenticated"


_get_github_token = get_github_token


def _cache_paths(cache_dir: Path, url: str, accept: str) -> tuple[Path, Path]:
    key = hashlib.sha256(f"{url}\0{accept}".encode("utf-8")).hexdigest()
    return cache_dir / f"{key}.meta.json", cache_dir / f"{key}.body"


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("cache target must be a regular file")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=path.parent, delete=False
        ) as tmp:
            tmp_path = tmp.name
            tmp.write(data)
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            Path(tmp_path).unlink(missing_ok=True)


def _read_http_cache(
    cache_dir: Path, url: str, accept: str
) -> tuple[dict[str, Any], bytes] | None:
    meta_path, body_path = _cache_paths(cache_dir, url, accept)
    if not meta_path.is_file() or not body_path.is_file():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(meta, dict) or meta.get("url") != url:
            return None
        body = body_path.read_bytes()
        return meta, body
    except (OSError, ValueError):
        return None


def _write_http_cache(
    cache_dir: Path,
    url: str,
    accept: str,
    *,
    status: int,
    final_url: str,
    resp_headers: dict[str, str],
    body: bytes,
    now_epoch: float,
) -> None:
    meta_path, body_path = _cache_paths(cache_dir, url, accept)
    safe_headers = {
        k: v
        for k, v in resp_headers.items()
        if k not in ("set-cookie", "authorization", "content-encoding")
    }
    meta = {
        "url": url,
        "final_url": final_url,
        "status": int(status),
        "fetched_at": float(now_epoch),
        "etag": resp_headers.get("etag"),
        "last_modified": resp_headers.get("last-modified"),
        "cache_control": resp_headers.get("cache-control"),
        "max_age_s": parse_max_age(resp_headers.get("cache-control")),
        "headers": safe_headers,
    }
    try:
        _atomic_write_bytes(body_path, body)
        _atomic_write_bytes(
            meta_path, json.dumps(meta, separators=(",", ":")).encode("utf-8")
        )
    except (OSError, ValueError):
        pass


def http_get(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    accept: str = "*/*",
    user_agent: str = "sota-tracker/2 (read-only metadata)",
    max_bytes: int = MAX_DOC_BYTES,
    timeout: float = DEFAULT_READ_TIMEOUT,
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
    tls_handshake_timeout: float = DEFAULT_TLS_HANDSHAKE_TIMEOUT,
    max_retries: int = DEFAULT_MAX_RETRIES,
    backoff_seconds: tuple[float, ...] = DEFAULT_BACKOFF_SECONDS,
    allowed_hosts: frozenset[str] | set[str] | None = None,
    github_token: str | None = None,
    urlopen_fn: Any = None,
    use_cache: bool = False,
    cache_dir: Path | None = None,
    cache_ttl_seconds: float | None = None,
    honor_cache_control: bool = True,
) -> tuple[int, str, dict[str, str], bytes]:
    """Hardened HTTPS GET with gzip, optional ETag/TTL disk cache, and fail-closed byte cap."""
    validate_url(url, allowed_hosts=allowed_hosts)
    host = (urlparse(url).hostname or "").casefold()
    req_headers: dict[str, str] = {
        "User-Agent": user_agent,
        "Accept": accept,
    }
    if headers:
        for k, v in headers.items():
            if k.casefold() == "authorization" and host != "api.github.com":
                continue
            req_headers[k] = v
    if not any(k.casefold() == "accept-encoding" for k in req_headers):
        req_headers["Accept-Encoding"] = "gzip"
    if github_token and host == "api.github.com":
        if not isinstance(github_token, str) or not _TOKEN_RE.fullmatch(github_token):
            raise ValueError("refusing malformed GitHub token")
        req_headers["Authorization"] = f"Bearer {github_token}"

    use_custom_urlopen = urlopen_fn is not None and urlopen_fn is not urllib.request.urlopen
    active_cache_dir: Path | None = None
    cached_entry: tuple[dict[str, Any], bytes] | None = None
    now_epoch = time.time()

    if use_cache and (not use_custom_urlopen or cache_dir is not None):
        active_cache_dir = cache_dir if cache_dir is not None else DEFAULT_HTTP_CACHE_DIR
        cached_entry = _read_http_cache(active_cache_dir, url, accept)
        if cached_entry is not None:
            c_meta, c_body = cached_entry
            age_s = now_epoch - float(c_meta.get("fetched_at") or 0.0)
            if 0.0 <= age_s:
                eff_ttl: float | None = cache_ttl_seconds
                if eff_ttl is None and honor_cache_control:
                    srv_ma = c_meta.get("max_age_s")
                    if isinstance(srv_ma, (int, float)) and srv_ma > 0:
                        eff_ttl = float(srv_ma)
                if eff_ttl is not None and age_s <= eff_ttl:
                    c_hdrs = dict(c_meta.get("headers") or {})
                    c_hdrs["x-sota-cache"] = "ttl_hit"
                    return (
                        int(c_meta.get("status") or 200),
                        str(c_meta.get("final_url") or url),
                        c_hdrs,
                        c_body,
                    )
            # Attach conditional validators for ETag / Last-Modified 304 revalidation.
            if c_meta.get("etag") and not any(
                k.casefold() == "if-none-match" for k in req_headers
            ):
                req_headers["If-None-Match"] = str(c_meta["etag"])
            if c_meta.get("last_modified") and not any(
                k.casefold() == "if-modified-since" for k in req_headers
            ):
                req_headers["If-Modified-Since"] = str(c_meta["last_modified"])

    attempts = 1 if use_custom_urlopen else max(1, int(max_retries))
    last_err: Exception | None = None
    for attempt in range(attempts):
        req = Request(url, headers=dict(req_headers))
        try:
            if use_custom_urlopen:
                resp_cm = urlopen_fn(req, timeout=timeout)
            else:
                opener = build_safe_opener(
                    allowed_hosts=allowed_hosts,
                    connect_timeout=connect_timeout,
                    tls_handshake_timeout=tls_handshake_timeout,
                )
                resp_cm = opener.open(req, timeout=timeout)
            with resp_cm as resp:
                final_url = resp.geturl() if hasattr(resp, "geturl") else url
                if final_url:
                    validate_url(final_url, allowed_hosts=allowed_hosts)
                raw_hdrs = getattr(resp, "headers", None) or {}
                resp_headers = (
                    {k.lower(): v for k, v in raw_hdrs.items()}
                    if hasattr(raw_hdrs, "items")
                    else {}
                )
                status = int(getattr(resp, "status", 200))
                if status == 304 and cached_entry is not None:
                    c_meta, c_body = cached_entry
                    merged_hdrs = dict(c_meta.get("headers") or {})
                    merged_hdrs.update(resp_headers)
                    merged_hdrs["x-sota-cache"] = "304_revalidated"
                    if active_cache_dir is not None:
                        _write_http_cache(
                            active_cache_dir,
                            url,
                            accept,
                            status=int(c_meta.get("status") or 200),
                            final_url=str(c_meta.get("final_url") or url),
                            resp_headers=merged_hdrs,
                            body=c_body,
                            now_epoch=time.time(),
                        )
                    return (
                        int(c_meta.get("status") or 200),
                        str(c_meta.get("final_url") or url),
                        merged_hdrs,
                        c_body,
                    )
                body = resp.read(max_bytes + 1)
                if len(body) > max_bytes:
                    raise ValueError(
                        f"response exceeded {max_bytes} byte cap for {final_url}"
                    )
                if "gzip" in (resp_headers.get("content-encoding") or "").casefold():
                    body = _decompress_gzip_bounded(body, max_bytes, str(final_url))
                if active_cache_dir is not None and status == 200:
                    _write_http_cache(
                        active_cache_dir,
                        url,
                        accept,
                        status=status,
                        final_url=str(final_url),
                        resp_headers=resp_headers,
                        body=body,
                        now_epoch=time.time(),
                    )
                return status, str(final_url), resp_headers, body
        except HTTPError as exc:
            if exc.code == 304 and cached_entry is not None:
                c_meta, c_body = cached_entry
                merged_hdrs = dict(c_meta.get("headers") or {})
                if exc.headers and hasattr(exc.headers, "items"):
                    merged_hdrs.update({k.lower(): v for k, v in exc.headers.items()})
                merged_hdrs["x-sota-cache"] = "304_revalidated"
                if active_cache_dir is not None:
                    _write_http_cache(
                        active_cache_dir,
                        url,
                        accept,
                        status=int(c_meta.get("status") or 200),
                        final_url=str(c_meta.get("final_url") or url),
                        resp_headers=merged_hdrs,
                        body=c_body,
                        now_epoch=time.time(),
                    )
                return (
                    int(c_meta.get("status") or 200),
                    str(c_meta.get("final_url") or url),
                    merged_hdrs,
                    c_body,
                )
            last_err = exc
            if (
                exc.code in _RETRYABLE_HTTP_CODES
                and attempt + 1 < attempts
                and not use_custom_urlopen
            ):
                delay = (
                    backoff_seconds[attempt]
                    if attempt < len(backoff_seconds)
                    else backoff_seconds[-1]
                )
                time.sleep(delay)
                continue
            raise
        except OSError as exc:
            last_err = exc
            if attempt + 1 < attempts and not use_custom_urlopen:
                delay = (
                    backoff_seconds[attempt]
                    if attempt < len(backoff_seconds)
                    else backoff_seconds[-1]
                )
                time.sleep(delay)
                continue
            raise
    if last_err is not None:
        raise last_err
    raise OSError(f"failed to fetch {url}")


def http_get_json(
    url: str,
    *,
    max_bytes: int = MAX_JSON_BYTES,
    **kwargs: Any,
) -> Any:
    """Convenience HTTPS GET returning decoded JSON with fail-closed byte cap."""
    kwargs.setdefault("accept", "application/json")
    _, _, _, body = http_get(url, max_bytes=max_bytes, **kwargs)
    return json.loads(body.decode("utf-8"))
