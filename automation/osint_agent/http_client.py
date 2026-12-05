"""Shared HTTP client with strict per-provider policies and zero hidden transport retries."""

from __future__ import annotations

import codecs
import contextlib
import contextvars
import email.utils
import ipaddress
import re
import socket
import sys
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urljoin, urlparse

import requests
import urllib3.connection
import urllib3.connectionpool
import urllib3.exceptions
import urllib3.poolmanager
from requests.adapters import HTTPAdapter

from .config import ProjectSettings
from .logging_utils import redact_text


@dataclass(frozen=True)
class HttpPolicy:
    name: str
    timeout_sec: float = 30.0
    max_response_bytes: int = 5_000_000
    max_retries: int = 0
    backoff_base_sec: float = 0.0
    backoff_max_sec: float = 0.0
    respect_retry_after: bool = False
    max_retry_after_sec: float = 60.0
    retry_on_statuses: frozenset[int] = frozenset()
    user_agent: str = "Mozilla/5.0 (compatible; OSINTResearchStudent/1.0)"
    block_private_networks: bool = False
    max_redirects: int = 5


@dataclass
class HttpFetchResult:
    ok: bool
    status_code: int | None
    final_url: str
    headers: dict[str, str] = field(default_factory=dict)
    text: str = ""
    error: str = ""
    error_type: str = ""
    attempts: int = 0
    truncated: bool = False
    retry_after_used: float | None = None


def build_gdelt_http_policy(settings: ProjectSettings) -> HttpPolicy:
    """GDELT collector policy: bounded backoff + Retry-After on 429/5xx, never bypasses 403."""
    return HttpPolicy(
        name="gdelt",
        timeout_sec=settings.gdelt_timeout_sec,
        max_response_bytes=settings.gdelt_max_response_bytes,
        max_retries=settings.gdelt_max_retries,
        backoff_base_sec=settings.gdelt_backoff_base_sec,
        backoff_max_sec=settings.gdelt_backoff_max_sec,
        respect_retry_after=True,
        max_retry_after_sec=settings.gdelt_max_retry_after_sec,
        retry_on_statuses=frozenset({429, 500, 502, 503, 504}),
        user_agent=settings.user_agent,
    )


def build_page_http_policy(settings: ProjectSettings) -> HttpPolicy:
    """Page pre-inspection policy: single attempt, respects HTTP 403/WAF blocks, SSRF-safe redirects, 2 MB cap."""
    return HttpPolicy(
        name="page_inspector",
        timeout_sec=settings.page_timeout_sec,
        max_response_bytes=settings.page_max_response_bytes,
        max_retries=0,
        respect_retry_after=False,
        retry_on_statuses=frozenset(),
        user_agent=settings.user_agent,
        block_private_networks=True,
        max_redirects=5,
    )


def build_llm_http_policy(settings: ProjectSettings, timeout_sec: float | None = None) -> HttpPolicy:
    """Paid/free LLM HTTP policy: strictly ZERO automatic retries."""
    if int(settings.mistral_max_retries) != 0:
        raise ValueError("LLM HTTP automatic retries must remain disabled (mistral_max_retries=0).")
    return HttpPolicy(
        name="llm_zero_retry",
        timeout_sec=timeout_sec if timeout_sec is not None else settings.mistral_timeout_sec,
        max_response_bytes=5_000_000,
        max_retries=int(settings.mistral_max_retries),
        backoff_base_sec=0.0,
        backoff_max_sec=0.0,
        respect_retry_after=False,
        max_retry_after_sec=0.0,
        retry_on_statuses=frozenset(),
        user_agent=settings.user_agent,
    )


def build_gemini_http_options(timeout_ms: int = 120_000):
    """Build google-genai HttpOptions with SDK-level retries explicitly disabled (attempts=1)."""
    from google.genai import types

    return types.HttpOptions(
        timeout=timeout_ms,
        retry_options=types.HttpRetryOptions(attempts=1),
    )


def parse_retry_after_seconds(
    header_value: str | None,
    *,
    now_fn: Callable[[], datetime] | None = None,
) -> float | None:
    """Parse exact server-requested numeric or HTTP-date Retry-After wait without shortening it."""
    if not header_value:
        return None
    raw = str(header_value).strip()
    if not raw:
        return None
    try:
        secs = float(raw)
        return max(0.0, secs)
    except ValueError:
        pass
    try:
        target = email.utils.parsedate_to_datetime(raw)
        if target.tzinfo is None:
            target = target.replace(tzinfo=timezone.utc)
        now = now_fn() if now_fn is not None else datetime.now(timezone.utc)
        delta = (target - now).total_seconds()
        return max(0.0, delta)
    except Exception:
        return None


_HEADER_CHARSET_RE = re.compile(r"""charset\s*=\s*["']?([A-Za-z0-9._-]+)["']?""", re.IGNORECASE)
_META_CHARSET_RE = re.compile(
    rb"""<meta\b[^>]{0,256}?\bcharset\s*=\s*["']?\s*([A-Za-z0-9._-]+)""",
    re.IGNORECASE,
)
_META_HTTP_EQUIV_RE = re.compile(
    rb"""<meta\b[^>]{0,256}?content\s*=\s*["'][^"']*charset\s*=\s*([A-Za-z0-9._-]+)""",
    re.IGNORECASE,
)


def _is_valid_codec(encoding_name: str | None) -> str | None:
    if not encoding_name or not isinstance(encoding_name, str):
        return None
    cleaned = encoding_name.strip().strip("\"'")
    if not cleaned:
        return None
    try:
        codecs.lookup(cleaned)
    except LookupError:
        return None
    return cleaned


def _safe_encoding(response: object) -> str:
    enc = getattr(response, "encoding", None)
    return _is_valid_codec(enc) or "utf-8"


def resolve_response_encoding(response: object, raw_bytes: bytes) -> str:
    """Resolve response text encoding from BOM, Content-Type charset, HTML meta, strict UTF-8, or fallback."""
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"

    headers = getattr(response, "headers", None) or {}
    content_type = ""
    if isinstance(headers, dict) or hasattr(headers, "get"):
        content_type = str(headers.get("Content-Type") or headers.get("content-type") or "")
    header_match = _HEADER_CHARSET_RE.search(content_type)
    if header_match:
        codec = _is_valid_codec(header_match.group(1))
        if codec:
            return codec

    head_sample = raw_bytes[:8192]
    for meta_re in (_META_CHARSET_RE, _META_HTTP_EQUIV_RE):
        meta_match = meta_re.search(head_sample)
        if meta_match:
            codec = _is_valid_codec(meta_match.group(1).decode("ascii", errors="ignore"))
            if codec:
                return codec

    # Many modern servers omit '; charset=utf-8' in Content-Type, making requests default to ISO-8859-1.
    try:
        raw_bytes.decode("utf-8", errors="strict")
        return "utf-8"
    except UnicodeDecodeError:
        pass

    apparent = _is_valid_codec(getattr(response, "apparent_encoding", None))
    if apparent:
        return apparent
    return _safe_encoding(response)


def _read_bounded_body(response: requests.Response, max_bytes: int) -> tuple[str, bool]:
    """Read response text up to max_bytes safely for both real streams and unit-test mocks."""
    chunks: list[bytes] = []
    total = 0
    truncated = False

    iter_fn = getattr(response, "iter_content", None)
    used_stream = False
    if callable(iter_fn):
        try:
            iterator = iter_fn(chunk_size=16384)
            # Only treat as iterable byte stream if yielding actual bytes/bytearray chunks.
            first_peek = next(iter(iterator), None)
            if first_peek is None:
                raw_fallback_text = getattr(response, "text", None)
                raw_fallback_bytes = getattr(response, "content", None)
                has_nonempty_text = isinstance(raw_fallback_text, str) and len(raw_fallback_text) > 0
                has_nonempty_bytes = isinstance(raw_fallback_bytes, (bytes, bytearray)) and len(raw_fallback_bytes) > 0
                used_stream = not (has_nonempty_text or has_nonempty_bytes)
            elif isinstance(first_peek, (bytes, bytearray)):
                used_stream = True
                for chunk in _chain_first(first_peek, iterator):
                    if not chunk:
                        continue
                    remaining = max_bytes - total
                    if remaining <= 0:
                        truncated = True
                        break
                    if len(chunk) > remaining:
                        chunks.append(bytes(chunk[:remaining]))
                        total += remaining
                        truncated = True
                        break
                    chunks.append(bytes(chunk))
                    total += len(chunk)
        except StopIteration:
            used_stream = True
        except TypeError:
            used_stream = False
        finally:
            if used_stream:
                close_fn = getattr(response, "close", None)
                if callable(close_fn):
                    try:
                        close_fn()
                    except Exception:
                        pass

    if used_stream:
        raw_bytes = b"".join(chunks)
        encoding = resolve_response_encoding(response, raw_bytes)
        return raw_bytes.decode(encoding, errors="replace"), truncated

    # Fallback path (e.g. unit-test Mock response returning .text directly)
    raw_content = getattr(response, "content", None)
    if isinstance(raw_content, (bytes, bytearray)):
        if len(raw_content) > max_bytes:
            truncated = True
            raw_content = raw_content[:max_bytes]
        raw_bytes = bytes(raw_content)
        encoding = resolve_response_encoding(response, raw_bytes)
        return raw_bytes.decode(encoding, errors="replace"), truncated

    raw_text = getattr(response, "text", "")
    text_str = raw_text if isinstance(raw_text, str) else str(raw_text or "")
    encoded = text_str.encode("utf-8", errors="replace")
    if len(encoded) > max_bytes:
        truncated = True
        return encoded[:max_bytes].decode("utf-8", errors="replace"), True
    return text_str, False


def _chain_first(first: bytes | bytearray, rest):
    yield first
    for item in rest:
        yield item


def _endpoint_key(url: str) -> str:
    parsed = urlparse((url or "").strip())
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{parsed.path}"


_BLOCKED_HOSTNAMES: frozenset[str] = frozenset({
    "localhost",
    "metadata.google.internal",
    "metadata",
})
_BLOCKED_HOST_SUFFIXES: tuple[str, ...] = (".localhost", ".local", ".internal", ".arpa")
_REDIRECT_STATUSES: frozenset[int] = frozenset({301, 302, 303, 307, 308})
_SENSITIVE_CROSS_ORIGIN_HEADERS: frozenset[str] = frozenset({
    "authorization",
    "proxy-authorization",
    "cookie",
})
_IPV4_CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")


class SSRFBlockedError(requests.exceptions.RequestException):
    """Raised when an outbound HTTP request or connection fails SSRF security validation."""


# Thread/async-safe per-hop pinned target context: (canonical_host, port, pinned_public_ips).
_ACTIVE_SSRF_PIN: contextvars.ContextVar[tuple[str, int, tuple[str, ...]] | None] = (
    contextvars.ContextVar("_active_ssrf_pin", default=None)
)


@contextlib.contextmanager
def _pinned_target_context(
    canonical_host: str,
    port: int,
    pinned_ips: tuple[str, ...],
) -> Iterator[None]:
    """Bind validated public IPs to the current execution context for connection-level pinning."""
    token = _ACTIVE_SSRF_PIN.set((canonical_host, int(port), pinned_ips))
    try:
        yield
    finally:
        _ACTIVE_SSRF_PIN.reset(token)


def _extract_ssrf_blocked_error(exc: BaseException | None) -> SSRFBlockedError | None:
    """Unwrap SSRFBlockedError if wrapped inside urllib3/requests exception chains."""
    seen: set[int] = set()
    stack: list[BaseException] = []
    if exc is not None:
        stack.append(exc)
    while stack:
        cur = stack.pop()
        obj_id = id(cur)
        if obj_id in seen:
            continue
        seen.add(obj_id)
        if isinstance(cur, SSRFBlockedError):
            return cur
        for attr_name in ("__cause__", "__context__", "reason"):
            nested = getattr(cur, attr_name, None)
            if isinstance(nested, BaseException):
                stack.append(nested)
        for arg in getattr(cur, "args", ()) or ():
            if isinstance(arg, BaseException):
                stack.append(arg)
    return None


def _normalize_host_key(host: str) -> str:
    """Canonicalize an IP literal or hostname (strip brackets/trailing dot, IDNA-normalize)."""
    candidate = str(host or "").strip()
    if candidate.startswith("[") and candidate.endswith("]"):
        candidate = candidate[1:-1].strip()
    candidate = candidate.rstrip(".")
    if not candidate:
        raise ValueError("empty hostname")
    if "%" in candidate or any(ch.isspace() or ord(ch) < 32 for ch in candidate):
        raise ValueError("invalid characters or scope ID in hostname")
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        pass
    try:
        ascii_host = candidate.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise ValueError(f"invalid hostname encoding: {exc}") from exc
    if not ascii_host or ".." in ascii_host:
        raise ValueError("malformed hostname")
    return ascii_host


def _is_non_public_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True for any loopback, private, link-local, CGNAT, mapped, multicast, or non-global IP."""
    if isinstance(ip_obj, ipaddress.IPv6Address):
        # Block all IPv4-mapped IPv6 addresses outright so IPv4 targets cannot hide inside ::ffff:0:0/96.
        if ip_obj.ipv4_mapped is not None:
            return True
        if ip_obj.sixtofour is not None and _is_non_public_ip(ip_obj.sixtofour):
            return True
        teredo = ip_obj.teredo
        if teredo is not None and (_is_non_public_ip(teredo[0]) or _is_non_public_ip(teredo[1])):
            return True
    elif ip_obj in _IPV4_CGNAT_NETWORK:
        return True

    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or not ip_obj.is_global
    )


def _is_mock_obj(obj: object) -> bool:
    return getattr(type(obj), "__module__", "").startswith("unittest.mock")


def _should_resolve_dns() -> bool:
    if _is_mock_obj(socket.getaddrinfo):
        return True
    return not _is_mock_obj(socket.socket)


def _parse_http_target(url: str) -> tuple[bool, str, str, str, int, bool]:
    """Parse and validate HTTP/HTTPS target URL syntax without network access."""
    raw = str(url or "").strip()
    if not raw:
        return False, "empty URL", "", "", 0, False
    try:
        parsed = urlparse(raw)
    except ValueError as exc:
        return False, f"malformed URL ({exc})", "", "", 0, False

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return False, f"disallowed scheme '{scheme or 'none'}'", scheme, "", 0, False
    if parsed.username is not None or parsed.password is not None:
        return False, "embedded URL credentials are prohibited", scheme, "", 0, False

    raw_hostname = parsed.hostname
    if not raw_hostname:
        return False, "missing hostname", scheme, "", 0, False

    try:
        explicit_port = parsed.port
    except ValueError as exc:
        return False, f"invalid URL port ({exc})", scheme, "", 0, False

    if explicit_port is not None:
        if explicit_port < 1 or explicit_port > 65535:
            return False, f"out-of-range port {explicit_port}", scheme, "", 0, False
        port = int(explicit_port)
    else:
        port = 443 if scheme == "https" else 80

    try:
        host = _normalize_host_key(raw_hostname)
    except ValueError as exc:
        return False, f"invalid hostname ({exc})", scheme, "", port, False

    if host in _BLOCKED_HOSTNAMES or host.endswith(_BLOCKED_HOST_SUFFIXES):
        return False, f"non-public hostname '{host}'", scheme, host, port, False

    try:
        ipaddress.ip_address(host)
        is_ip_literal = True
    except ValueError:
        is_ip_literal = False

    return True, "", scheme, host, port, is_ip_literal


def validate_and_resolve_public_http_url(
    url: str,
    *,
    resolve_dns: bool | None = None,
) -> tuple[bool, str, tuple[str, ...], str, int]:
    """Validate URL safety and return pinned public IP addresses for connection binding."""
    ok, reason, _scheme, host, port, is_ip_literal = _parse_http_target(url)
    if not ok:
        return False, reason, (), host, port

    if is_ip_literal:
        ip_literal = ipaddress.ip_address(host)
        if _is_non_public_ip(ip_literal):
            return False, f"non-public IP literal '{host}'", (), host, port
        return True, "", (str(ip_literal),), host, port

    should_dns = _should_resolve_dns() if resolve_dns is None else bool(resolve_dns)
    if not should_dns:
        return True, "", (), host, port

    try:
        infos = socket.getaddrinfo(host, port, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM)
    except OSError as exc:
        return False, f"DNS resolution failed for '{host}' ({exc})", (), host, port

    if not infos:
        return False, f"DNS resolution returned no addresses for '{host}'", (), host, port

    resolved_ips: list[str] = []
    seen_ips: set[str] = set()
    for _family, _socktype, _proto, _canonname, sockaddr in infos:
        if not sockaddr:
            return False, f"malformed DNS address record for '{host}'", (), host, port
        raw_addr = str(sockaddr[0]).strip()
        if "%" in raw_addr:
            return False, f"hostname '{host}' resolved to scoped/link-local IP '{raw_addr}'", (), host, port
        try:
            resolved_ip = ipaddress.ip_address(raw_addr)
        except ValueError:
            return False, f"hostname '{host}' resolved to unparseable IP '{raw_addr}'", (), host, port
        if _is_non_public_ip(resolved_ip):
            return False, f"hostname '{host}' resolved to non-public IP '{resolved_ip}'", (), host, port
        canonical_ip = str(resolved_ip)
        if canonical_ip not in seen_ips:
            seen_ips.add(canonical_ip)
            resolved_ips.append(canonical_ip)

    if not resolved_ips:
        return False, f"DNS resolution yielded no public IPs for '{host}'", (), host, port

    return True, "", tuple(resolved_ips), host, port


def validate_public_http_url(url: str, *, resolve_dns: bool | None = None) -> tuple[bool, str]:
    """Validate that url uses http/https and targets a public host/IP (blocks SSRF to local/private/metadata targets)."""
    ok, reason, _pinned_ips, _host, _port = validate_and_resolve_public_http_url(url, resolve_dns=resolve_dns)
    return ok, reason


def _connect_pinned_socket(
    conn_obj: object,
    host: str,
    port: int,
    timeout: Any,
    source_address: Any,
    socket_options: Any,
) -> tuple[socket.socket, str]:
    """Connect directly to pre-validated pinned public IPs without re-resolving DNS."""
    try:
        lookup_host = _normalize_host_key(host)
        target_port = int(port)
    except ValueError as exc:
        raise SSRFBlockedError(f"Invalid pinned connection target ({exc})") from exc

    pin = _ACTIVE_SSRF_PIN.get()
    if pin is None:
        raise SSRFBlockedError(f"Unpinned outbound connection blocked for '{lookup_host}:{target_port}'")

    pinned_host, pinned_port, pinned_ips = pin
    if pinned_host != lookup_host or int(pinned_port) != target_port or not pinned_ips:
        raise SSRFBlockedError(
            f"Pinned target mismatch for '{lookup_host}:{target_port}' "
            f"(expected '{pinned_host}:{pinned_port}')"
        )

    validated_targets: list[tuple[int, str]] = []
    for raw_ip in pinned_ips:
        try:
            ip_obj = ipaddress.ip_address(raw_ip)
        except ValueError as exc:
            raise SSRFBlockedError(f"Invalid pinned IP address '{raw_ip}'") from exc
        if _is_non_public_ip(ip_obj):
            raise SSRFBlockedError(f"Blocked non-public pinned IP address '{ip_obj}'")
        family = socket.AF_INET6 if ip_obj.version == 6 else socket.AF_INET
        validated_targets.append((family, str(ip_obj)))

    last_timeout_err: TimeoutError | None = None
    last_os_err: OSError | None = None

    for family, ip_str in validated_targets:
        sock: socket.socket | None = None
        try:
            sock = socket.socket(family, socket.SOCK_STREAM)
            if socket_options:
                setsockopt_fn = getattr(sock, "setsockopt", None)
                if callable(setsockopt_fn):
                    for opt in socket_options:
                        setsockopt_fn(*opt)
            if timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                settimeout_fn = getattr(sock, "settimeout", None)
                if callable(settimeout_fn):
                    settimeout_fn(timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect((ip_str, target_port))
            sys.audit("http.client.connect", conn_obj, getattr(conn_obj, "host", lookup_host), target_port)
            return sock, ip_str
        except (TimeoutError, socket.timeout) as exc:
            last_timeout_err = exc
        except OSError as exc:
            last_os_err = exc
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass

    if last_timeout_err is not None and last_os_err is None:
        raise urllib3.exceptions.ConnectTimeoutError(
            conn_obj,  # type: ignore[arg-type]
            f"Connection to {lookup_host} timed out. (connect timeout={timeout})",
        ) from last_timeout_err
    if last_os_err is not None:
        raise urllib3.exceptions.NewConnectionError(
            conn_obj,  # type: ignore[arg-type]
            f"Failed to establish a new pinned connection: {last_os_err}",
        ) from last_os_err
    raise SSRFBlockedError(f"No usable pinned public IP available for '{lookup_host}:{target_port}'")


class _PinnedHTTPConnection(urllib3.connection.HTTPConnection):
    """urllib3 HTTPConnection that binds sockets strictly to pre-validated pinned IPs."""

    def _new_conn(self) -> socket.socket:
        sock, peer_ip = _connect_pinned_socket(
            self,
            self._dns_host,
            int(self.port),
            self.timeout,
            self.source_address,
            self.socket_options,
        )
        self._pinned_peer_ip = peer_ip
        return sock


class _PinnedHTTPSConnection(urllib3.connection.HTTPSConnection):
    """urllib3 HTTPSConnection that binds TCP sockets to pinned IPs while keeping TLS SNI/hostname checks."""

    def _new_conn(self) -> socket.socket:
        sock, peer_ip = _connect_pinned_socket(
            self,
            self._dns_host,
            int(self.port),
            self.timeout,
            self.source_address,
            self.socket_options,
        )
        self._pinned_peer_ip = peer_ip
        return sock


class _PinnedHTTPConnectionPool(urllib3.connectionpool.HTTPConnectionPool):
    ConnectionCls = _PinnedHTTPConnection


class _PinnedHTTPSConnectionPool(urllib3.connectionpool.HTTPSConnectionPool):
    ConnectionCls = _PinnedHTTPSConnection


class _PinnedPoolManager(urllib3.poolmanager.PoolManager):
    """PoolManager restricted to IP-pinned HTTP/HTTPS connection pools."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.pool_classes_by_scheme = {
            "http": _PinnedHTTPConnectionPool,
            "https": _PinnedHTTPSConnectionPool,
        }


class _PinnedPublicHTTPAdapter(HTTPAdapter):
    """requests HTTPAdapter enforcing connection-level IP pinning, strict TLS, and zero proxies."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._pin_lock = threading.Lock()
        self._last_pins_by_origin: dict[tuple[str, int], tuple[str, ...]] = {}
        super().__init__(*args, **kwargs)

    def init_poolmanager(
        self,
        connections: int,
        maxsize: int,
        block: bool = False,
        **pool_kwargs: Any,
    ) -> None:
        self._pool_connections = connections
        self._pool_maxsize = maxsize
        self._pool_block = block
        self.poolmanager = _PinnedPoolManager(
            num_pools=connections,
            maxsize=maxsize,
            block=block,
            **pool_kwargs,
        )

    def proxy_manager_for(self, proxy: str, **proxy_kwargs: Any) -> Any:
        raise SSRFBlockedError("Proxy connections are prohibited when private network blocking is enabled")

    def send(
        self,
        request: requests.PreparedRequest,
        stream: bool = False,
        timeout: Any = None,
        verify: Any = True,
        cert: Any = None,
        proxies: dict[str, str] | None = None,
    ) -> requests.Response:
        if verify is False or not verify:
            raise SSRFBlockedError("Disabling TLS certificate verification is prohibited for private-network-guarded requests")
        if proxies:
            raise SSRFBlockedError("Proxy usage is prohibited for private-network-guarded requests")

        ok, reason, _scheme, canonical_host, port, _is_ip = _parse_http_target(request.url or "")
        if not ok:
            raise SSRFBlockedError(f"Blocked non-public URL at adapter layer ({reason})")

        pin = _ACTIVE_SSRF_PIN.get()
        if pin is None:
            raise SSRFBlockedError(f"Unpinned request blocked at adapter layer for '{canonical_host}:{port}'")

        pinned_host, pinned_port, pinned_ips = pin
        if pinned_host != canonical_host or int(pinned_port) != port or not pinned_ips:
            raise SSRFBlockedError(f"Pinned target mismatch at adapter layer for '{canonical_host}:{port}'")

        for raw_ip in pinned_ips:
            try:
                ip_obj = ipaddress.ip_address(raw_ip)
            except ValueError as exc:
                raise SSRFBlockedError(f"Invalid pinned IP '{raw_ip}'") from exc
            if _is_non_public_ip(ip_obj):
                raise SSRFBlockedError(f"Blocked non-public pinned IP '{ip_obj}'")

        origin_key = (canonical_host, port)
        with self._pin_lock:
            previous_pins = self._last_pins_by_origin.get(origin_key)
            if previous_pins is not None and previous_pins != pinned_ips:
                # Never reuse keep-alive sockets if the validated IP set for this origin changed.
                self.poolmanager.clear()
            elif len(self._last_pins_by_origin) > 256:
                self._last_pins_by_origin.clear()
                self.poolmanager.clear()
            self._last_pins_by_origin[origin_key] = pinned_ips

        try:
            return super().send(
                request,
                stream=stream,
                timeout=timeout,
                verify=verify,
                cert=cert,
                proxies={},
            )
        except Exception as exc:
            ssrf_exc = _extract_ssrf_blocked_error(exc)
            if ssrf_exc is not None:
                raise ssrf_exc from exc
            raise


def _close_response_quietly(resp: object) -> None:
    close_fn = getattr(resp, "close", None)
    if callable(close_fn):
        try:
            close_fn()
        except Exception:
            pass


def _strip_sensitive_cross_origin_headers(headers: dict[str, str]) -> dict[str, str]:
    return {
        k: v
        for k, v in headers.items()
        if str(k).lower() not in _SENSITIVE_CROSS_ORIGIN_HEADERS
    }


def _has_configured_proxies(session: object) -> bool:
    proxies_attr = getattr(session, "proxies", None)
    if isinstance(proxies_attr, dict):
        return any(bool(v) for v in proxies_attr.values())
    return False


class HttpClient:
    """Explicit-policy HTTP client wrapping a requests.Session with zero transport retries."""

    def __init__(
        self,
        policy: HttpPolicy,
        secrets: Iterable[str] = (),
        sleep_fn: Callable[[float], None] = time.sleep,
        session: requests.Session | None = None,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.policy = policy
        self._secrets = list(secrets)
        self._sleep = sleep_fn
        self._clock = clock_fn
        self._deferred_endpoints: dict[str, tuple[float, float, int]] = {}
        if session is not None:
            self._session = session
            if self.policy.block_private_networks and not _is_mock_obj(session):
                try:
                    self._session.trust_env = False
                except Exception:
                    pass
                if isinstance(session, requests.Session):
                    pinned_adapter = _PinnedPublicHTTPAdapter(max_retries=0)
                    self._session.mount("http://", pinned_adapter)
                    self._session.mount("https://", pinned_adapter)
        else:
            sess = requests.Session()
            # Explicitly disable hidden urllib3 transport retries; policy owns all retry logic.
            if self.policy.block_private_networks:
                sess.trust_env = False
                sess.proxies = {}
                adapter: HTTPAdapter = _PinnedPublicHTTPAdapter(max_retries=0)
            else:
                adapter = HTTPAdapter(max_retries=0)
            sess.mount("http://", adapter)
            sess.mount("https://", adapter)
            self._session = sess

    def _compute_backoff(self, retry_index: int) -> float:
        delay = self.policy.backoff_base_sec * (2**retry_index)
        if self.policy.backoff_max_sec > 0:
            delay = min(delay, self.policy.backoff_max_sec)
        return max(0.0, delay)

    def _request_once_with_redirect_guard(
        self,
        *,
        method: str,
        url: str,
        params: dict[str, str] | None,
        headers: dict[str, str],
        json_body: dict | None,
        allow_redirects: bool,
        attempt: int,
        last_retry_after: float | None,
        initial_pin: tuple[tuple[str, ...], str, int] | None = None,
    ) -> tuple[requests.Response | None, str, HttpFetchResult | None]:
        current_url = url
        current_method = method.upper()
        current_params = params
        current_headers = dict(headers)
        current_json = json_body
        redirect_hops = 0
        pending_pin = initial_pin

        while True:
            current_origin: tuple[str, str, int] | None = None
            if self.policy.block_private_networks:
                if _has_configured_proxies(self._session):
                    return (
                        None,
                        current_url,
                        HttpFetchResult(
                            ok=False,
                            status_code=None,
                            final_url=current_url,
                            error="Blocked outbound request: proxies are prohibited when private network blocking is enabled",
                            error_type="blocked_private_network",
                            attempts=attempt,
                            retry_after_used=last_retry_after,
                        ),
                    )
                if pending_pin is None:
                    allowed, reason, pinned_ips, canonical_host, port = validate_and_resolve_public_http_url(current_url)
                    if not allowed:
                        return (
                            None,
                            current_url,
                            HttpFetchResult(
                                ok=False,
                                status_code=None,
                                final_url=current_url,
                                error=f"Blocked non-public URL ({reason})",
                                error_type="blocked_private_network",
                                attempts=attempt,
                                retry_after_used=last_retry_after,
                            ),
                        )
                else:
                    pinned_ips, canonical_host, port = pending_pin
                pending_pin = None

                current_scheme = urlparse(current_url).scheme.lower()
                current_origin = (current_scheme, canonical_host, port)

                ctx = (
                    _pinned_target_context(canonical_host, port, pinned_ips)
                    if pinned_ips
                    else contextlib.nullcontext()
                )
                try:
                    with ctx:
                        resp = self._session.request(
                            method=current_method,
                            url=current_url,
                            params=current_params,
                            headers=current_headers,
                            json=current_json,
                            timeout=self.policy.timeout_sec,
                            allow_redirects=False,
                            proxies={},
                            verify=True,
                            stream=True,
                        )
                except SSRFBlockedError as exc:
                    return (
                        None,
                        current_url,
                        HttpFetchResult(
                            ok=False,
                            status_code=None,
                            final_url=current_url,
                            error=redact_text(str(exc), self._secrets),
                            error_type="blocked_private_network",
                            attempts=attempt,
                            retry_after_used=last_retry_after,
                        ),
                    )
                except Exception as exc:
                    ssrf_exc = _extract_ssrf_blocked_error(exc)
                    if ssrf_exc is not None:
                        return (
                            None,
                            current_url,
                            HttpFetchResult(
                                ok=False,
                                status_code=None,
                                final_url=current_url,
                                error=redact_text(str(ssrf_exc), self._secrets),
                                error_type="blocked_private_network",
                                attempts=attempt,
                                retry_after_used=last_retry_after,
                            ),
                        )
                    raise
            else:
                resp = self._session.request(
                    method=current_method,
                    url=current_url,
                    params=current_params,
                    headers=current_headers,
                    json=current_json,
                    timeout=self.policy.timeout_sec,
                    allow_redirects=allow_redirects,
                    stream=True,
                )

            status = int(resp.status_code)
            resp_headers = {str(k): str(v) for k, v in (getattr(resp, "headers", None) or {}).items()}
            if self.policy.block_private_networks and allow_redirects and status in _REDIRECT_STATUSES:
                location = (resp_headers.get("Location") or resp_headers.get("location") or "").strip()
                if location:
                    _close_response_quietly(resp)
                    if redirect_hops >= max(0, int(self.policy.max_redirects)):
                        return (
                            None,
                            current_url,
                            HttpFetchResult(
                                ok=False,
                                status_code=status,
                                final_url=current_url,
                                headers=resp_headers,
                                error=f"Too many redirects (>{self.policy.max_redirects})",
                                error_type="blocked_private_network",
                                attempts=attempt,
                                retry_after_used=last_retry_after,
                            ),
                        )
                    next_url = urljoin(current_url, location)
                    allowed, reason, next_ips, next_host, next_port = validate_and_resolve_public_http_url(next_url)
                    if not allowed:
                        return (
                            None,
                            current_url,
                            HttpFetchResult(
                                ok=False,
                                status_code=status,
                                final_url=current_url,
                                headers=resp_headers,
                                error=f"Blocked non-public redirect target ({reason})",
                                error_type="blocked_private_network",
                                attempts=attempt,
                                retry_after_used=last_retry_after,
                            ),
                        )
                    next_scheme = urlparse(next_url).scheme.lower()
                    next_origin = (next_scheme, next_host, next_port)
                    if current_origin is not None and next_origin != current_origin:
                        current_headers = _strip_sensitive_cross_origin_headers(current_headers)
                        if next_host != current_origin[1]:
                            cookie_jar = getattr(self._session, "cookies", None)
                            clear_fn = getattr(cookie_jar, "clear", None)
                            if callable(clear_fn):
                                try:
                                    clear_fn()
                                except Exception:
                                    pass
                    if status == 303 or (status in {301, 302} and current_method == "POST"):
                        current_method = "GET"
                        current_json = None
                        current_headers = {
                            k: v
                            for k, v in current_headers.items()
                            if str(k).lower() not in {"content-length", "content-type"}
                        }
                    redirect_hops += 1
                    current_url = next_url
                    current_params = None
                    pending_pin = (next_ips, next_host, next_port)
                    continue
            return resp, current_url, None

    def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        json_body: dict | None = None,
        allow_redirects: bool = True,
    ) -> HttpFetchResult:
        initial_pin: tuple[tuple[str, ...], str, int] | None = None
        if self.policy.block_private_networks:
            allowed, reason, pinned_ips, canonical_host, port = validate_and_resolve_public_http_url(url)
            if not allowed:
                return HttpFetchResult(
                    ok=False,
                    status_code=None,
                    final_url=url,
                    error=f"Blocked non-public URL ({reason})",
                    error_type="blocked_private_network",
                    attempts=0,
                )
            initial_pin = (pinned_ips, canonical_host, port)

        endpoint = _endpoint_key(url)
        active_defer = self._deferred_endpoints.get(endpoint)
        if active_defer is not None:
            defer_until, orig_ra, orig_status = active_defer
            now = self._clock()
            if now < defer_until:
                remaining = defer_until - now
                return HttpFetchResult(
                    ok=False,
                    status_code=orig_status,
                    final_url=url,
                    error=(
                        f"Endpoint deferred due to prior Retry-After {orig_ra:.1f}s "
                        f"({remaining:.1f}s remaining); request skipped"
                    ),
                    error_type="deferred_retry_after",
                    attempts=0,
                    retry_after_used=orig_ra,
                )
            self._deferred_endpoints.pop(endpoint, None)

        req_headers = {"User-Agent": self.policy.user_agent}
        if headers:
            req_headers.update(headers)

        max_attempts = 1 + max(0, int(self.policy.max_retries))
        last_retry_after: float | None = None

        for attempt in range(1, max_attempts + 1):
            try:
                resp, effective_url, blocked_result = self._request_once_with_redirect_guard(
                    method=method,
                    url=url,
                    params=params,
                    headers=req_headers,
                    json_body=json_body,
                    allow_redirects=allow_redirects,
                    attempt=attempt,
                    last_retry_after=last_retry_after,
                    initial_pin=initial_pin if attempt == 1 else None,
                )
            except SSRFBlockedError as exc:
                msg = redact_text(str(exc), self._secrets)
                return HttpFetchResult(
                    ok=False,
                    status_code=None,
                    final_url=url,
                    error=msg,
                    error_type="blocked_private_network",
                    attempts=attempt,
                    retry_after_used=last_retry_after,
                )
            except requests.Timeout as exc:
                msg = redact_text(f"{type(exc).__name__}: {exc}", self._secrets)
                if attempt < max_attempts:
                    wait_s = self._compute_backoff(attempt - 1)
                    if wait_s > 0:
                        self._sleep(wait_s)
                    continue
                return HttpFetchResult(
                    ok=False,
                    status_code=None,
                    final_url=url,
                    error=msg,
                    error_type="timeout",
                    attempts=attempt,
                    retry_after_used=last_retry_after,
                )
            except requests.RequestException as exc:
                ssrf_exc = _extract_ssrf_blocked_error(exc)
                if ssrf_exc is not None:
                    return HttpFetchResult(
                        ok=False,
                        status_code=None,
                        final_url=url,
                        error=redact_text(str(ssrf_exc), self._secrets),
                        error_type="blocked_private_network",
                        attempts=attempt,
                        retry_after_used=last_retry_after,
                    )
                msg = redact_text(f"{type(exc).__name__}: {exc}", self._secrets)
                if attempt < max_attempts:
                    wait_s = self._compute_backoff(attempt - 1)
                    if wait_s > 0:
                        self._sleep(wait_s)
                    continue
                return HttpFetchResult(
                    ok=False,
                    status_code=None,
                    final_url=url,
                    error=msg,
                    error_type="network",
                    attempts=attempt,
                    retry_after_used=last_retry_after,
                )

            if blocked_result is not None or resp is None:
                return blocked_result  # type: ignore[return-value]

            resp_headers = {str(k): str(v) for k, v in (getattr(resp, "headers", None) or {}).items()}
            status = int(resp.status_code)
            final_url = str(getattr(resp, "url", "") or effective_url)

            if status in self.policy.retry_on_statuses:
                ra_raw = resp_headers.get("Retry-After") or resp_headers.get("retry-after")
                ra = parse_retry_after_seconds(ra_raw) if self.policy.respect_retry_after else None
                if ra is not None and ra > self.policy.max_retry_after_sec:
                    self._deferred_endpoints[endpoint] = (self._clock() + ra, ra, status)
                    close_fn = getattr(resp, "close", None)
                    if callable(close_fn):
                        try:
                            close_fn()
                        except Exception:
                            pass
                    return HttpFetchResult(
                        ok=False,
                        status_code=status,
                        final_url=final_url,
                        headers=resp_headers,
                        error=(
                            f"Server requested Retry-After {ra:.1f}s exceeding max acceptable wait "
                            f"{self.policy.max_retry_after_sec:.1f}s; query deferred"
                        ),
                        error_type="deferred_retry_after",
                        attempts=attempt,
                        retry_after_used=ra,
                    )
                if attempt < max_attempts:
                    close_fn = getattr(resp, "close", None)
                    if callable(close_fn):
                        try:
                            close_fn()
                        except Exception:
                            pass
                    if ra is not None:
                        wait_s = ra
                        last_retry_after = ra
                    else:
                        wait_s = self._compute_backoff(attempt - 1)
                    if wait_s > 0:
                        self._sleep(wait_s)
                    continue

            # Reject oversized responses up front when Content-Length explicitly declares so.
            cl_raw = resp_headers.get("Content-Length") or resp_headers.get("content-length")
            if cl_raw:
                try:
                    if int(cl_raw) > self.policy.max_response_bytes:
                        close_fn = getattr(resp, "close", None)
                        if callable(close_fn):
                            try:
                                close_fn()
                            except Exception:
                                pass
                        return HttpFetchResult(
                            ok=False,
                            status_code=status,
                            final_url=final_url,
                            headers=resp_headers,
                            error=f"Response Content-Length ({cl_raw}) exceeds limit ({self.policy.max_response_bytes} bytes)",
                            error_type="response_too_large",
                            attempts=attempt,
                            truncated=True,
                            retry_after_used=last_retry_after,
                        )
                except ValueError:
                    pass

            body_text, truncated = _read_bounded_body(resp, self.policy.max_response_bytes)
            clean_body = redact_text(body_text, self._secrets) if status >= 400 else body_text

            if status >= 400:
                return HttpFetchResult(
                    ok=False,
                    status_code=status,
                    final_url=final_url,
                    headers=resp_headers,
                    text=clean_body,
                    error=f"HTTP {status}",
                    error_type="rate_limited" if status == 429 else "http_error",
                    attempts=attempt,
                    truncated=truncated,
                    retry_after_used=last_retry_after,
                )

            return HttpFetchResult(
                ok=True,
                status_code=status,
                final_url=final_url,
                headers=resp_headers,
                text=body_text,
                attempts=attempt,
                truncated=truncated,
                retry_after_used=last_retry_after,
            )

        return HttpFetchResult(
            ok=False,
            status_code=None,
            final_url=url,
            error="HTTP request exhausted attempts",
            error_type="unknown",
            attempts=max_attempts,
            retry_after_used=last_retry_after,
        )
