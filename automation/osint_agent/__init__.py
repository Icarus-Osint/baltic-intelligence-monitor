"""Shared Phase 1 infrastructure for the Baltic OSINT Research Agent.

Provides centralized secret-redacting logging, configuration loading, URL
comparison utilities, per-provider HTTP policies, and an LLM-independent
GDELT DOC 2.0 collector with diagnostics and coverage-gap tracking.
"""

from .config import (
    DEFAULT_GDELT_SEARCHES,
    ProjectSettings,
    allocate_output_path,
    compute_date_window,
    load_env_secret,
    load_settings,
)
from .gdelt_collector import (
    GdeltCollectionResult,
    GdeltQueryDiagnostic,
    GdeltQueryResult,
    collect_gdelt_categories,
    collect_gdelt_query,
    inspect_page_metadata,
    walk_jsonld,
)
from .http_client import (
    HttpClient,
    HttpFetchResult,
    HttpPolicy,
    build_gdelt_http_policy,
    build_gemini_http_options,
    build_llm_http_policy,
    build_page_http_policy,
    parse_retry_after_seconds,
)
from .logging_utils import (
    SecretRedactingFilter,
    configure_logging,
    log_exception_redacted,
    redact_text,
)
from .url_utils import (
    TRACKING_QUERY_PARAMS,
    TRACKING_QUERY_PREFIXES,
    normalize_url,
    normalize_url_for_comparison,
)

__all__ = [
    "DEFAULT_GDELT_SEARCHES",
    "GdeltCollectionResult",
    "GdeltQueryDiagnostic",
    "GdeltQueryResult",
    "HttpClient",
    "HttpFetchResult",
    "HttpPolicy",
    "ProjectSettings",
    "SecretRedactingFilter",
    "TRACKING_QUERY_PARAMS",
    "TRACKING_QUERY_PREFIXES",
    "allocate_output_path",
    "build_gdelt_http_policy",
    "build_gemini_http_options",
    "build_llm_http_policy",
    "build_page_http_policy",
    "collect_gdelt_categories",
    "collect_gdelt_query",
    "compute_date_window",
    "configure_logging",
    "inspect_page_metadata",
    "load_env_secret",
    "load_settings",
    "log_exception_redacted",
    "normalize_url",
    "normalize_url_for_comparison",
    "parse_retry_after_seconds",
    "redact_text",
    "walk_jsonld",
]
