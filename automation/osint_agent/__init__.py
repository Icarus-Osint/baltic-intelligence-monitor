"""Shared infrastructure for the Baltic OSINT Research Agent (Phases 1–3)."""

from .config import (
    DEFAULT_GDELT_SEARCHES,
    ProjectSettings,
    allocate_output_path,
    compute_date_window,
    load_env_secret,
    load_settings,
)
from .config_loader import (
    ConfigValidationError,
    GuardrailsConfig,
    PricingConfig,
    load_guardrails_config,
    load_pricing_config,
    load_queries_config,
    validate_all_configs,
)
from .deduplicator import (
    DeduplicationResult,
    DuplicateRecord,
    deduplicate_candidates,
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
from .models import (
    ALLOWED_INSPECTION_STATES,
    CandidateRecord,
    assign_candidate_ids,
    mark_not_inspected_beyond_limit,
)
from .url_utils import (
    TRACKING_QUERY_PARAMS,
    TRACKING_QUERY_PREFIXES,
    normalize_url,
    normalize_url_for_comparison,
)

__all__ = [
    "ALLOWED_INSPECTION_STATES",
    "CandidateRecord",
    "ConfigValidationError",
    "DEFAULT_GDELT_SEARCHES",
    "DeduplicationResult",
    "DuplicateRecord",
    "GdeltCollectionResult",
    "GdeltQueryDiagnostic",
    "GdeltQueryResult",
    "GuardrailsConfig",
    "HttpClient",
    "HttpFetchResult",
    "HttpPolicy",
    "PricingConfig",
    "ProjectSettings",
    "SecretRedactingFilter",
    "TRACKING_QUERY_PARAMS",
    "TRACKING_QUERY_PREFIXES",
    "allocate_output_path",
    "assign_candidate_ids",
    "build_gdelt_http_policy",
    "build_gemini_http_options",
    "build_llm_http_policy",
    "build_page_http_policy",
    "collect_gdelt_categories",
    "collect_gdelt_query",
    "compute_date_window",
    "configure_logging",
    "deduplicate_candidates",
    "inspect_page_metadata",
    "load_env_secret",
    "load_guardrails_config",
    "load_pricing_config",
    "load_queries_config",
    "load_settings",
    "log_exception_redacted",
    "mark_not_inspected_beyond_limit",
    "normalize_url",
    "normalize_url_for_comparison",
    "parse_retry_after_seconds",
    "redact_text",
    "validate_all_configs",
    "walk_jsonld",
]
