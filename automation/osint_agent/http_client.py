"""Shared HTTP client with strict per-provider policies and zero hidden transport retries."""

from __future__ import annotations

import email.utils
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlparse

import requests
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
    """Page pre-inspection policy: single attempt, respects HTTP 403/WAF blocks, 2 MB cap."""
    return HttpPolicy(
        name="page_inspector",
        timeout_sec=settings.page_timeout_sec,
        max_response_bytes=settings.page_max_response_bytes,
        max_retries=0,
        respect_retry_after=False,
        retry_on_statuses=frozenset(),
        user_agent=settings.user_agent,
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


def _safe_encoding(response: object) -> str:
    enc = getattr(response, "encoding", None)
    return enc if isinstance(enc, str) and enc.strip() else "utf-8"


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
        encoding = _safe_encoding(response)
        raw_bytes = b"".join(chunks)
        return raw_bytes.decode(encoding, errors="replace"), truncated

    # Fallback path (e.g. unit-test Mock response returning .text directly)
    raw_content = getattr(response, "content", None)
    if isinstance(raw_content, (bytes, bytearray)):
        if len(raw_content) > max_bytes:
            truncated = True
            raw_content = raw_content[:max_bytes]
        encoding = _safe_encoding(response)
        return bytes(raw_content).decode(encoding, errors="replace"), truncated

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
        else:
            sess = requests.Session()
            # Explicitly disable hidden urllib3 transport retries; policy owns all retry logic.
            adapter = HTTPAdapter(max_retries=0)
            sess.mount("http://", adapter)
            sess.mount("https://", adapter)
            self._session = sess

    def _compute_backoff(self, retry_index: int) -> float:
        delay = self.policy.backoff_base_sec * (2**retry_index)
        if self.policy.backoff_max_sec > 0:
            delay = min(delay, self.policy.backoff_max_sec)
        return max(0.0, delay)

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
                resp = self._session.request(
                    method=method.upper(),
                    url=url,
                    params=params,
                    headers=req_headers,
                    json=json_body,
                    timeout=self.policy.timeout_sec,
                    allow_redirects=allow_redirects,
                    stream=True,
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

            resp_headers = {str(k): str(v) for k, v in (getattr(resp, "headers", None) or {}).items()}
            status = int(resp.status_code)
            final_url = str(getattr(resp, "url", "") or url)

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
