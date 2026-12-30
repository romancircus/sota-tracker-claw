"""Shared hardened HTTPS-only IPv4-first transport for sota-tracker-claw tools.

Stdlib-only, Python >= 3.9 compatible. Designed for read-only metadata discovery
and upstream prompt-guide verification across media_candidates.py and prompt_guides.py.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import socket
import ssl
import subprocess
import time
import urllib.request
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

_RETRYABLE_HTTP_CODES = frozenset({429, 502, 503, 504})
_TOKEN_RE = re.compile(r"^[\x21-\x7e]+$")
_BEARER_SECRET_RE = re.compile(r"(?i)\bBearer\s+[^\s'\"]+")
_GH_TOKEN_LITERAL_RE = re.compile(r"\b(?:gh[opusr]_|github_pat_)[A-Za-z0-9_]+")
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
) -> tuple[int, str, dict[str, str], bytes]:
    """Hardened HTTPS GET with split timeouts, retry backoff, and fail-closed byte cap."""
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
    if github_token and host == "api.github.com":
        if not isinstance(github_token, str) or not _TOKEN_RE.fullmatch(github_token):
            raise ValueError("refusing malformed GitHub token")
        req_headers["Authorization"] = f"Bearer {github_token}"

    use_custom_urlopen = urlopen_fn is not None and urlopen_fn is not urllib.request.urlopen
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
                body = resp.read(max_bytes + 1)
                if len(body) > max_bytes:
                    raise ValueError(
                        f"response exceeded {max_bytes} byte cap for {final_url}"
                    )
                status = getattr(resp, "status", 200)
                return int(status), str(final_url), resp_headers, body
        except HTTPError as exc:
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
