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
from .http_client import HttpClient, build_gdelt_http_policy, build_page_http_policy
from .url_utils import normalize_url_for_comparison


@dataclass
class GdeltQueryDiagnostic:
    category: str
    query: str
    status: str  # ok | ok_empty | error_rate_limited | error_http | error_timeout | error_network | error_malformed_json | error_response_too_large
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

    @property
    def all_queries_failed(self) -> bool:
        return bool(self.diagnostics) and all(d.status.startswith("error_") for d in self.diagnostics)

    def to_diagnostics_payload(self) -> dict[str, Any]:
        return {
            "raw_count": self.raw_count,
            "unique_count": self.unique_count,
            "duplicate_count": self.duplicate_count,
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
        cleaned.append({
            "title": str(article.get("title") or "").strip(),
            "url": raw_url,
            "normalized_url": normalize_url_for_comparison(raw_url),
            "domain": str(article.get("domain") or urlparse(raw_url).netloc).strip(),
            "language": str(article.get("language") or "Unknown").strip(),
            "source_country": str(article.get("sourcecountry") or "Unknown").strip(),
            "gdelt_seen_date": str(article.get("seendate") or "").strip(),
            "discovery_category": category,
        })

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
    """Collect GDELT candidates across categories, preserving raw URLs and full diagnostics."""
    cfg = settings or load_settings()
    http = client or HttpClient(policy=build_gdelt_http_policy(cfg), sleep_fn=sleep_fn)

    collected: dict[str, dict[str, Any]] = {}
    diagnostics: list[GdeltQueryDiagnostic] = []
    coverage_gaps: list[dict[str, Any]] = []
    zero_result_categories: list[str] = []
    raw_count = 0
    duplicate_count = 0

    for idx, (category, query) in enumerate(searches):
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
            # Compatibility adapter when a caller or mock supplies a plain list[dict].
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
        raw_count += len(q_res.articles)

        if q_res.diagnostic.status.startswith("error_"):
            coverage_gaps.append({
                "category": category,
                "status": q_res.diagnostic.status,
                "http_status": q_res.diagnostic.http_status,
                "error": q_res.diagnostic.error,
            })
        elif q_res.diagnostic.status == "ok_empty":
            zero_result_categories.append(category)

        for item in q_res.articles:
            orig_url = str(item.get("url") or "").strip()
            if not orig_url:
                continue
            norm_key = str(item.get("normalized_url") or "") or normalize_url_for_comparison(orig_url)
            if not norm_key:
                continue
            if norm_key in collected:
                duplicate_count += 1
                continue
            stored = dict(item)
            stored.setdefault("normalized_url", norm_key)
            collected[norm_key] = stored

        if idx < len(searches) - 1 and cfg.gdelt_request_interval_sec > 0:
            sleep_fn(cfg.gdelt_request_interval_sec)

    if coverage_gaps:
        logging.warning(
            "Eksik GDELT kapsamı (kapsam boşlukları): %s",
            ", ".join(f"{g['category']}({g['status']})" for g in coverage_gaps),
        )

    candidates = list(collected.values())[: cfg.max_unique_candidates]
    return GdeltCollectionResult(
        candidates=candidates,
        raw_count=raw_count,
        unique_count=len(candidates),
        duplicate_count=duplicate_count,
        diagnostics=diagnostics,
        coverage_gaps=coverage_gaps,
        zero_result_categories=zero_result_categories,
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


def inspect_page_metadata(
    candidate: dict[str, Any],
    *,
    settings: ProjectSettings | None = None,
    client: HttpClient | None = None,
) -> dict[str, Any]:
    """Perform a single non-bypassing HTML metadata inspection for one candidate."""
    cfg = settings or load_settings()
    http = client or HttpClient(policy=build_page_http_policy(cfg))

    result = dict(candidate)
    result.update({
        "page_access_status": "Not accessible",
        "page_title": "",
        "publisher_from_page": "",
        "publication_date_from_page": "",
        "page_text_excerpt": "",
        "automated_check_note": "Not independently verified; Antigravity must inspect the original page.",
    })

    res = http.request("GET", str(candidate.get("url") or ""), allow_redirects=True)
    if res.final_url and (res.status_code is not None):
        result["final_url"] = res.final_url
    if res.status_code is not None:
        result["http_status"] = res.status_code

    if res.error_type == "timeout":
        result["page_access_status"] = "Request failed: Timeout"
        return result
    if res.error_type == "network":
        err_prefix = res.error.split(":", 1)[0] if res.error else "RequestException"
        result["page_access_status"] = f"Request failed: {err_prefix}"
        return result
    if res.error_type == "response_too_large" and res.status_code is None:
        result["page_access_status"] = "Skipped: response size exceeded limit"
        return result
    if res.status_code is not None and res.status_code >= 400:
        result["page_access_status"] = f"HTTP {res.status_code}; content not inspected"
        return result

    content_type = res.headers.get("Content-Type", "")
    if "html" not in content_type.lower() and not res.text.lstrip().startswith("<"):
        result["page_access_status"] = f"Accessible, non-HTML content ({content_type or 'unknown type'})"
        return result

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
        result.update({
            "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
            "page_title": page_title[:500],
            "publisher_from_page": publisher[:250],
            "publication_date_from_page": pub_date[:120],
            "page_text_excerpt": text[: cfg.page_text_limit],
        })
        return result
    except Exception as exc:
        result["page_access_status"] = f"Page parsing issue: {type(exc).__name__}"
        return result
