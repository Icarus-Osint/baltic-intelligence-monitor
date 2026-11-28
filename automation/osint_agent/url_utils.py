"""Conservative URL comparison utilities preserving raw URLs and document parameters."""

from __future__ import annotations

from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

TRACKING_QUERY_PARAMS: frozenset[str] = frozenset({
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "utm_id",
    "utm_name",
    "utm_cid",
    "utm_reader",
    "utm_viz_id",
    "utm_pubreferrer",
    "utm_swu",
    "fbclid",
    "gclid",
    "dclid",
    "gbraid",
    "wbraid",
    "msclkid",
    "mc_cid",
    "mc_eid",
    "yclid",
    "_ga",
    "_gl",
    "igshid",
    "si",
    "spm",
})

TRACKING_QUERY_PREFIXES: tuple[str, ...] = ("utm_",)


def _is_tracking_param(name: str) -> bool:
    low = (name or "").strip().lower()
    if not low:
        return False
    return low in TRACKING_QUERY_PARAMS or any(low.startswith(prefix) for prefix in TRACKING_QUERY_PREFIXES)


def normalize_url_for_comparison(url: str) -> str:
    """Build a normalized comparison key without altering the original source URL.

    Removes only URL fragments and explicitly recognized tracking parameters
    (such as utm_* or fbclid). Preserves meaningful query parameters, document
    identifiers (e.g. uri=CELEX:...), repeated parameters, and unknown parameters.
    """
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
        if not parsed.scheme or not parsed.netloc:
            return raw

        scheme = parsed.scheme.lower()
        netloc = parsed.netloc.lower()
        if scheme == "http" and netloc.endswith(":80"):
            netloc = netloc[:-3]
        elif scheme == "https" and netloc.endswith(":443"):
            netloc = netloc[:-4]

        path = parsed.path.rstrip("/")
        pairs = parse_qsl(parsed.query, keep_blank_values=True)
        kept_pairs = [(k, v) for (k, v) in pairs if not _is_tracking_param(k)]
        kept_pairs.sort(key=lambda pair: (pair[0], pair[1]))
        normalized_query = urlencode(kept_pairs, doseq=True)

        return urlunparse((scheme, netloc, path, parsed.params, normalized_query, ""))
    except Exception:
        return raw


# Backward-compatible function alias; callers must still store raw 'url' separately.
normalize_url = normalize_url_for_comparison
