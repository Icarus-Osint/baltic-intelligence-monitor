"""Shared Research Validation Engine (guardrails, provenance locking, zero-discard accounting)."""

from .accounting import (
    compute_accounting_summary,
    synthesize_consolidated_output,
)
from .guardrails import (
    align_relevance_explanation,
    check_access_narrative_consistency,
    check_geographic_grounding,
    evaluate_geographic_grounding,
    evaluate_thesis_relevance_guardrail,
    expected_page_access_verification_status,
    infer_thesis_relevance_tier,
    is_official_source_domain,
    normalize_space,
    resolve_guardrails,
    validate_event_date_provenance,
)
from .provenance import (
    assign_candidate_ids,
    audit_urls,
    build_input_snapshot,
    build_url_lookup,
    lock_and_validate_record,
    make_non_valid_entry,
    validate_structured_batch,
)

__all__ = [
    "align_relevance_explanation",
    "assign_candidate_ids",
    "audit_urls",
    "build_input_snapshot",
    "build_url_lookup",
    "check_access_narrative_consistency",
    "check_geographic_grounding",
    "compute_accounting_summary",
    "evaluate_geographic_grounding",
    "evaluate_thesis_relevance_guardrail",
    "expected_page_access_verification_status",
    "infer_thesis_relevance_tier",
    "is_official_source_domain",
    "lock_and_validate_record",
    "make_non_valid_entry",
    "normalize_space",
    "resolve_guardrails",
    "synthesize_consolidated_output",
    "validate_event_date_provenance",
    "validate_structured_batch",
]
