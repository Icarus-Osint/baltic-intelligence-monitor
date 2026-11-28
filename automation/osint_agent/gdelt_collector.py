"""LLM-independent GDELT DOC 2.0 collector, diagnostics, and HTML metadata pre-inspector."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from .config import ProjectSettings, load_settings
from .deduplicator import deduplicate_candidates
from .http_client import HttpClient, build_gdelt_http_policy, build_page_http_policy
from .models import CandidateRecord
from .url_utils import normalize_url_for_comparison


@dataclass
class GdeltQueryDiagnostic:
    category: str
    query: str
    status: str  # ok | ok_empty | error_rate_limited | error_deferred_retry_after | error_http | error_timeout | error_network | error_malformed_json | error_response_too_large
    http_status: int | None
    returned_count: int
    attempts: int
    retry_after_used: float | None = None
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class GdeltQueryResult:
    articles: list[dict[str, Any]]
    diagnostic: GdeltQueryDiagnostic

    @property
    def ok(self) -> bool:
        return self.diagnostic.status in ("ok", "ok_empty")

    @property
    def status(self) -> str:
        return self.diagnostic.status

    def to_dict(self) -> dict[str, Any]:
        return {
            "articles": self.articles,
            "diagnostic": self.diagnostic.to_dict(),
        }


@dataclass
class GdeltCollectionResult:
    candidates: list[dict[str, Any]]
    raw_count: int
    unique_count: int
    duplicate_count: int
    diagnostics: list[GdeltQueryDiagnostic] = field(default_factory=list)
    coverage_gaps: list[dict[str, Any]] = field(default_factory=list)
    zero_result_categories: list[str] = field(default_factory=list)
    duplicate_candidates: list[dict[str, Any]] = field(default_factory=list)
    truncated_by_pool_cap: int = 0
    overflow_candidates: list[dict[str, Any]] = field(default_factory=list)

    @property
    def all_queries_failed(self) -> bool:
        return bool(self.diagnostics) and all(d.status.startswith("error_") for d in self.diagnostics)

    def to_diagnostics_payload(self) -> dict[str, Any]:
        return {
            "raw_count": self.raw_count,
            "unique_count": self.unique_count,
            "duplicate_count": self.duplicate_count,
            "truncated_by_pool_cap": self.truncated_by_pool_cap,
            "overflow_candidates_count": len(self.overflow_candidates),
            "queries": [d.to_dict() for d in self.diagnostics],
            "coverage_gaps": self.coverage_gaps,
            "zero_result_categories": self.zero_result_categories,
            "all_queries_failed": self.all_queries_failed,
        }


def collect_gdelt_query(
    query: str,
    start_utc: datetime,
    end_utc: datetime,
    category: str,
    *,
    settings: ProjectSettings | None = None,
    client: HttpClient | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> GdeltQueryResult:
    """Query GDELT DOC 2.0 once (with policy retries) and distinguish empty 200 vs failures."""
    cfg = settings or load_settings()
    http = client or HttpClient(policy=build_gdelt_http_policy(cfg), sleep_fn=sleep_fn)

    params = {
        "query": query,
        "mode": "ArtList",
        "format": "json",
        "maxrecords": str(cfg.gdelt_max_per_query),
        "sort": "DateDesc",
        "startdatetime": start_utc.strftime("%Y%m%d%H%M%S"),
        "enddatetime": end_utc.strftime("%Y%m%d%H%M%S"),
    }
    res = http.request("GET", cfg.gdelt_url, params=params)

    if not res.ok:
        status_map = {
            "rate_limited": "error_rate_limited",
            "deferred_retry_after": "error_deferred_retry_after",
            "timeout": "error_timeout",
            "response_too_large": "error_response_too_large",
            "http_error": "error_http",
        }
        diag_status = status_map.get(res.error_type, "error_network")
        logging.warning("GDELT sorgusu başarısız (%s): status=%s http=%s err=%s", category, diag_status, res.status_code, res.error)
        return GdeltQueryResult(
            articles=[],
            diagnostic=GdeltQueryDiagnostic(
                category=category,
                query=query,
                status=diag_status,
                http_status=res.status_code,
                returned_count=0,
                attempts=res.attempts,
                retry_after_used=res.retry_after_used,
                error=res.error,
            ),
        )

    if res.truncated:
        err = f"GDELT JSON response truncated at {cfg.gdelt_max_response_bytes} bytes limit"
        logging.warning("GDELT yanıtı boyut sınırına takıldı (%s): %s", category, err)
        return GdeltQueryResult(
            articles=[],
            diagnostic=GdeltQueryDiagnostic(
                category=category,
                query=query,
                status="error_response_too_large",
                http_status=res.status_code,
                returned_count=0,
                attempts=res.attempts,
                retry_after_used=res.retry_after_used,
                error=err,
            ),
        )

    try:
        payload = json.loads(res.text)
    except ValueError as exc:
        err = f"Invalid GDELT JSON: {exc}"
        logging.warning("GDELT JSON ayrıştırma hatası (%s): %s", category, err)
        return GdeltQueryResult(
            articles=[],
            diagnostic=GdeltQueryDiagnostic(
                category=category,
                query=query,
                status="error_malformed_json",
                http_status=res.status_code,
                returned_count=0,
                attempts=res.attempts,
                retry_after_used=res.retry_after_used,
                error=err,
            ),
        )

    if not isinstance(payload, dict):
        return GdeltQueryResult(
            articles=[],
            diagnostic=GdeltQueryDiagnostic(
                category=category,
                query=query,
                status="error_malformed_json",
                http_status=res.status_code,
                returned_count=0,
                attempts=res.attempts,
                error="Top-level GDELT JSON payload is not an object",
            ),
        )

    articles = payload.get("articles", [])
    if not isinstance(articles, list):
        return GdeltQueryResult(
            articles=[],
            diagnostic=GdeltQueryDiagnostic(
                category=category,
                query=query,
                status="ok_empty" if articles is None else "error_malformed_json",
                http_status=res.status_code,
                returned_count=0,
                attempts=res.attempts,
                error="" if articles is None else "GDELT 'articles' field is not a list",
            ),
        )

    cleaned: list[dict[str, Any]] = []
    for article in articles:
        if not isinstance(article, dict) or not article.get("url"):
            continue
        raw_url = str(article.get("url") or "").strip()
        rec = CandidateRecord(
            title=str(article.get("title") or "").strip(),
            url=raw_url,
            normalized_url=normalize_url_for_comparison(raw_url),
            domain=str(article.get("domain") or urlparse(raw_url).netloc).strip(),
            language=str(article.get("language") or "Unknown").strip() or "Unknown",
            source_country=str(article.get("sourcecountry") or "Unknown").strip() or "Unknown",
            gdelt_seen_date=str(article.get("seendate") or "").strip(),
            discovery_category=category,
            inspection_state="not_inspected",
        )
        cleaned.append(rec.to_dict())

    diag_status = "ok" if cleaned else "ok_empty"
    return GdeltQueryResult(
        articles=cleaned,
        diagnostic=GdeltQueryDiagnostic(
            category=category,
            query=query,
            status=diag_status,
            http_status=res.status_code,
            returned_count=len(cleaned),
            attempts=res.attempts,
            retry_after_used=res.retry_after_used,
        ),
    )


def collect_gdelt_categories(
    searches: Sequence[tuple[str, str]],
    start_utc: datetime,
    end_utc: datetime,
    *,
    settings: ProjectSettings | None = None,
    client: HttpClient | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    query_fn: Callable[..., GdeltQueryResult | list[dict[str, Any]]] | None = None,
) -> GdeltCollectionResult:
    """Collect GDELT candidates across categories, preserving raw URLs and explicit diagnostics."""
    cfg = settings or load_settings()
    http = client or HttpClient(policy=build_gdelt_http_policy(cfg), sleep_fn=sleep_fn)

    all_raw_items: list[dict[str, Any]] = []
    diagnostics: list[GdeltQueryDiagnostic] = []
    coverage_gaps: list[dict[str, Any]] = []
    zero_result_categories: list[str] = []
    deferred_endpoint_info: tuple[float, int | None, str] | None = None

    for idx, (category, query) in enumerate(searches):
        if deferred_endpoint_info is not None:
            def_ra, def_status, def_source_cat = deferred_endpoint_info
            diag = GdeltQueryDiagnostic(
                category=category,
                query=query,
                status="error_deferred_retry_after",
                http_status=def_status,
                returned_count=0,
                attempts=0,
                retry_after_used=def_ra,
                error=(
                    f"Skipped query due to active endpoint Retry-After {def_ra:.1f}s "
                    f"deferral triggered by category '{def_source_cat}'"
                ),
            )
            diagnostics.append(diag)
            coverage_gaps.append({
                "category": category,
                "status": diag.status,
                "http_status": diag.http_status,
                "error": diag.error,
                "retry_after_requested_sec": def_ra,
            })
            continue

        if query_fn is not None:
            raw_res = query_fn(query, start_utc, end_utc, category)
        else:
            raw_res = collect_gdelt_query(
                query,
                start_utc,
                end_utc,
                category,
                settings=cfg,
                client=http,
                sleep_fn=sleep_fn,
            )

        if isinstance(raw_res, GdeltQueryResult):
            q_res = raw_res
        else:
            items = list(raw_res or [])
            q_res = GdeltQueryResult(
                articles=items,
                diagnostic=GdeltQueryDiagnostic(
                    category=category,
                    query=query,
                    status="ok" if items else "ok_empty",
                    http_status=200,
                    returned_count=len(items),
                    attempts=1,
                ),
            )

        diagnostics.append(q_res.diagnostic)
        all_raw_items.extend(q_res.articles)

        if q_res.diagnostic.status == "error_deferred_retry_after" and q_res.diagnostic.retry_after_used is not None:
            deferred_endpoint_info = (
                float(q_res.diagnostic.retry_after_used),
                q_res.diagnostic.http_status,
                category,
            )

        if q_res.diagnostic.status.startswith("error_"):
            gap_entry: dict[str, Any] = {
                "category": category,
                "status": q_res.diagnostic.status,
                "http_status": q_res.diagnostic.http_status,
                "error": q_res.diagnostic.error,
            }
            if q_res.diagnostic.retry_after_used is not None:
                gap_entry["retry_after_requested_sec"] = q_res.diagnostic.retry_after_used
            coverage_gaps.append(gap_entry)
        elif q_res.diagnostic.status == "ok_empty":
            zero_result_categories.append(category)

        if (
            deferred_endpoint_info is None
            and idx < len(searches) - 1
            and cfg.gdelt_request_interval_sec > 0
        ):
            sleep_fn(cfg.gdelt_request_interval_sec)

    dedup = deduplicate_candidates(all_raw_items)
    if coverage_gaps:
        logging.warning(
            "Eksik GDELT kapsamı (kapsam boşlukları): %s",
            ", ".join(f"{g['category']}({g['status']})" for g in coverage_gaps),
        )

    capped_records = [rec.to_dict() for rec in dedup.unique_candidates[: cfg.max_unique_candidates]]
    overflow_records = [rec.to_dict() for rec in dedup.unique_candidates[cfg.max_unique_candidates :]]
    truncated_count = len(overflow_records)

    return GdeltCollectionResult(
        candidates=capped_records,
        raw_count=dedup.raw_count,
        unique_count=len(capped_records),
        duplicate_count=dedup.duplicate_count,
        diagnostics=diagnostics,
        coverage_gaps=coverage_gaps,
        zero_result_categories=zero_result_categories,
        duplicate_candidates=[d.to_dict() for d in dedup.duplicate_records],
        truncated_by_pool_cap=truncated_count,
        overflow_candidates=overflow_records,
    )


def walk_jsonld(obj: Any, found: dict[str, Any]) -> None:
    if isinstance(obj, dict):
        for key in ("datePublished", "dateCreated", "headline", "name", "articleBody"):
            if key in obj and key not in found and isinstance(obj[key], (str, int, float)):
                found[key] = obj[key]
        publisher = obj.get("publisher")
        if isinstance(publisher, dict) and "publisher" not in found:
            found["publisher"] = publisher.get("name")
        for value in obj.values():
            walk_jsonld(value, found)
    elif isinstance(obj, list):
        for item in obj:
            walk_jsonld(item, found)


_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _strip_control_chars(text: str) -> str:
    return _CONTROL_CHARS_RE.sub("", text or "")


def inspect_page_metadata(
    candidate: dict[str, Any] | CandidateRecord,
    *,
    settings: ProjectSettings | None = None,
    client: HttpClient | None = None,
) -> dict[str, Any]:
    """Perform a single non-bypassing HTML metadata inspection and return a uniform CandidateRecord dict."""
    cfg = settings or load_settings()
    http = client or HttpClient(policy=build_page_http_policy(cfg))

    rec = CandidateRecord.from_dict(candidate)
    rec.inspection_state = "inaccessible"
    rec.page_access_status = "Not accessible"
    rec.page_title = ""
    rec.publisher_from_page = ""
    rec.publication_date_from_page = ""
    rec.page_text_excerpt = ""

    res = http.request("GET", rec.url, allow_redirects=True)
    if res.final_url and (res.status_code is not None):
        rec.final_url = res.final_url
    if res.status_code is not None:
        rec.http_status = res.status_code

    if res.error_type == "blocked_private_network":
        rec.page_access_status = "Skipped: blocked non-public redirect or host"
        return rec.to_dict()
    if res.error_type == "timeout":
        rec.page_access_status = "Request failed: Timeout"
        return rec.to_dict()
    if res.error_type == "network":
        err_prefix = res.error.split(":", 1)[0] if res.error else "RequestException"
        rec.page_access_status = f"Request failed: {err_prefix}"
        return rec.to_dict()
    if res.error_type == "response_too_large" and res.status_code is None:
        rec.page_access_status = "Skipped: response size exceeded limit"
        return rec.to_dict()
    if res.status_code is not None and res.status_code >= 400:
        rec.page_access_status = f"HTTP {res.status_code}; content not inspected"
        return rec.to_dict()

    content_type = res.headers.get("Content-Type", "")
    if "html" not in content_type.lower() and not res.text.lstrip().startswith("<"):
        rec.inspection_state = "inspected"
        rec.page_access_status = f"Accessible, non-HTML content ({content_type or 'unknown type'})"
        return rec.to_dict()

    try:
        soup = BeautifulSoup(res.text, "html.parser")
        title_tag = soup.find("meta", attrs={"property": "og:title"}) or soup.find("meta", attrs={"name": "twitter:title"})
        page_title = (title_tag.get("content", "") if title_tag else "") or (
            soup.title.get_text(" ", strip=True) if soup.title else ""
        )
        site_tag = soup.find("meta", attrs={"property": "og:site_name"})
        publisher = site_tag.get("content", "") if site_tag else ""
        pub_date = ""
        for attrs in (
            {"property": "article:published_time"},
            {"name": "datePublished"},
            {"name": "pubdate"},
            {"name": "date"},
            {"property": "og:updated_time"},
        ):
            tag = soup.find("meta", attrs=attrs)
            if tag and tag.get("content"):
                pub_date = tag.get("content", "").strip()
                break

        jsonld_found: dict[str, Any] = {}
        for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
            try:
                walk_jsonld(json.loads(script.string or script.get_text()), jsonld_found)
            except (json.JSONDecodeError, TypeError):
                continue

        pub_date = pub_date or str(jsonld_found.get("datePublished") or jsonld_found.get("dateCreated") or "")
        publisher = publisher or str(jsonld_found.get("publisher") or "")
        page_title = page_title or str(jsonld_found.get("headline") or "")
        for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "header", "form"]):
            tag.decompose()
        article = soup.find("article") or soup.find("main") or soup.body or soup
        text = re.sub(r"\s+", " ", article.get_text(" ", strip=True)).strip()
        rec.inspection_state = "inspected"
        rec.page_access_status = "HTTP 200; HTML fetched (automated inspection only)"
        rec.page_title = _strip_control_chars(page_title)[:500]
        rec.publisher_from_page = _strip_control_chars(publisher)[:250]
        rec.publication_date_from_page = _strip_control_chars(pub_date)[:120]
        rec.page_text_excerpt = _strip_control_chars(text)[: cfg.page_text_limit]
        return rec.to_dict()
    except Exception as exc:
        rec.inspection_state = "inaccessible"
        rec.page_access_status = f"Page parsing issue: {type(exc).__name__}"
        return rec.to_dict()
