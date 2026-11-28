"""Deterministic provenance locking, URL integrity, and structured batch validation."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any

from ..config_loader import GuardrailsConfig
from ..models import CandidateRecord, assign_candidate_ids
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


def audit_urls(text: str, candidates: Sequence[dict[str, Any]]) -> tuple[list[str], list[str]]:
    allowed: set[str] = set()
    for item in candidates:
        for key in ("url", "final_url"):
            val = str(item.get(key) or "").strip()
            if val:
                allowed.add(val)
                allowed.add(val.rstrip("/"))
    found_raw = re.findall(r"https?://[^\s\)\]>\"'`\\]+", text)
    found_clean = [u.rstrip(".,;:!?") for u in found_raw]
    unmatched = [u for u in dict.fromkeys(found_clean) if u not in allowed and u.rstrip("/") not in allowed]
    return list(dict.fromkeys(found_clean)), unmatched


def build_url_lookup(candidates: Sequence[dict[str, Any]]) -> dict[str, int]:
    """Map exact/final/trailing-slash URLs to their candidate index in the input slice."""
    lookup: dict[str, int] = {}
    for idx, cand in enumerate(candidates):
        for key in ("url", "final_url"):
            val = str(cand.get(key) or "").strip()
            if val:
                lookup.setdefault(val, idx)
                lookup.setdefault(val.rstrip("/"), idx)
    return lookup


def build_input_snapshot(
    cand: dict[str, Any],
    *,
    guardrails: GuardrailsConfig | None = None,
) -> dict[str, Any]:
    """Preserve complete verbatim input provenance fields without altering anything."""
    cfg = resolve_guardrails(guardrails)
    pub_date = str(cand.get("publication_date_from_page") or "").strip() or "Belirlenemedi"
    norm_cand = CandidateRecord.from_dict(cand)
    return {
        "candidate_id": str(cand.get("candidate_id") or "").strip(),
        "original_url": str(cand.get("url") or "").strip(),
        "final_url": str(cand.get("final_url") or "").strip(),
        "original_title": str(cand.get("title") or "").strip() or str(cand.get("page_title") or "").strip(),
        "page_title_from_input": str(cand.get("page_title") or "").strip(),
        "publisher_domain": str(cand.get("domain") or "").strip(),
        "publisher_from_page": str(cand.get("publisher_from_page") or "").strip(),
        "publisher_country": str(cand.get("source_country") or "Unknown").strip(),
        "publication_language": str(cand.get("language") or "Unknown").strip(),
        "publication_date": pub_date,
        "gdelt_seen_date": str(cand.get("gdelt_seen_date") or "").strip(),
        "discovery_category": str(cand.get("discovery_category") or "").strip(),
        "inspection_state": norm_cand.inspection_state,
        "page_access_status": str(cand.get("page_access_status") or "").strip(),
        "http_status": cand.get("http_status"),
        "page_access_verification_status": expected_page_access_verification_status(cand),
        "factual_claim_verification_status": cfg.factual_claim_verification_default,
    }


def make_non_valid_entry(
    cand: dict[str, Any],
    batch_index: int,
    reasons: list[str],
    raw_model_record: dict[str, Any] | None = None,
    *,
    guardrails: GuardrailsConfig | None = None,
    extra_fields: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cfg = resolve_guardrails(guardrails)
    entry = build_input_snapshot(cand, guardrails=cfg)
    entry.update({
        "batch_index": batch_index,
        "reasons": list(reasons),
    })
    if raw_model_record is not None:
        entry["raw_model_record"] = raw_model_record
        if "geographic_relevance" in raw_model_record:
            grounded_geo, quarantined_geo, geo_errs, pub_flags = evaluate_geographic_grounding(
                raw_model_record.get("geographic_relevance"),
                cand,
                guardrails=cfg,
            )
            entry["geographic_relevance_model"] = list(raw_model_record.get("geographic_relevance") or [])
            entry["geographic_relevance_grounded"] = grounded_geo
            entry["quarantined_geographic_claims"] = quarantined_geo
            hard_errs = list(geo_errs) + list(pub_flags)
            for r in reasons:
                if r.startswith(("verification_violation:", "verification_access_mismatch:", "source_type_violation:", "primary_official_document_violation")):
                    hard_errs.append(r)
            if hard_errs:
                entry["hard_errors"] = list(dict.fromkeys(hard_errs))
    if extra_fields:
        entry.update(extra_fields)
    return entry


def lock_and_validate_record(
    rec: dict[str, Any],
    cand: dict[str, Any],
    rec_label: str,
    batch_index: int,
    audit: dict[str, Any],
    allow_legacy_url_lookup: bool = False,
    *,
    guardrails: GuardrailsConfig | None = None,
) -> tuple[dict[str, Any] | None, list[str]]:
    """Validate substantive fields, lock exact input provenance, and check access consistency."""
    cfg = resolve_guardrails(guardrails)
    rejection_reasons: list[str] = []
    review_flags: list[str] = []
    snapshot = build_input_snapshot(cand, guardrails=cfg)
    cid_or_url = snapshot["candidate_id"] or snapshot["original_url"]

    req_fields = (
        cfg.required_substantive_fields_legacy
        if allow_legacy_url_lookup and "candidate_id" not in rec
        else cfg.required_substantive_fields
    )
    for rf in req_fields:
        val = rec.get(rf)
        if val is None or (isinstance(val, str) and not val.strip()):
            audit["missing_record_fields"].append(f"{rec_label}:{rf}")
            rejection_reasons.append(f"missing_field:{rf}")

    # Page-access status is ALWAYS derived from input evidence; contradictions trigger review/rejection.
    raw_ver = str(
        rec.get("page_access_verification_status") or rec.get("verification_status") or ""
    ).strip()
    exp_ver = snapshot["page_access_verification_status"]
    if not raw_ver:
        audit["missing_record_fields"].append(f"{rec_label}:page_access_verification_status")
        rejection_reasons.append("missing_field:page_access_verification_status")
    elif raw_ver == "Verified" or raw_ver not in cfg.allowed_page_access_statuses:
        audit["verification_errors"].append(f"{rec_label}:invalid_page_access_status:{raw_ver}")
        rejection_reasons.append(f"verification_violation:{raw_ver}")
    elif exp_ver == "Not verified" and raw_ver == "Partially verified":
        audit["verification_errors"].append(
            f"{rec_label}:unauthorized_upgrade(got={raw_ver},expected={exp_ver})"
        )
        rejection_reasons.append(f"verification_access_mismatch:{raw_ver}!=expected({exp_ver})")
    elif exp_ver == "Partially verified" and raw_ver == "Not verified":
        flag = f"model_status_underclaimed_vs_input_evidence(model={raw_ver},input={exp_ver})"
        review_flags.append(flag)
        audit["contradictory_summary_flags"].append(f"{rec_label}:{flag}({cid_or_url})")

    review_flags.extend(
        check_access_narrative_consistency(cand, rec, rec_label, cid_or_url, audit, guardrails=cfg)
    )

    # Source type and primary official document check
    got_type = str(rec.get("source_type") or "").strip()
    raw_primary = rec.get("is_primary_official_document")
    is_primary = (raw_primary is True) or (isinstance(raw_primary, str) and raw_primary.strip().lower() == "true")
    domain = snapshot["publisher_domain"].lower()
    if got_type not in cfg.allowed_source_types:
        audit["source_type_errors"].append(f"{rec_label}:invalid_source_type:{got_type}")
        rejection_reasons.append(f"invalid_source_type:{got_type}")
    elif (domain in cfg.known_non_official_domains or not is_official_source_domain(domain, guardrails=cfg)) and got_type in (
        "Government/Official Document",
        "Academic Publication",
    ):
        if got_type == "Government/Official Document" or domain in cfg.known_non_official_domains:
            audit["source_type_errors"].append(
                f"{rec_label}:non_official_domain_misclassified_as_{got_type}({domain})"
            )
            rejection_reasons.append(f"source_type_violation:{got_type}")
    if (domain in cfg.known_non_official_domains or not is_official_source_domain(domain, guardrails=cfg)) and is_primary:
        audit["source_type_errors"].append(
            f"{rec_label}:non_official_domain_marked_is_primary_official_document({domain})"
        )
        rejection_reasons.append("primary_official_document_violation")

    # Language / country / title / date provenance checks & deterministic restoration from input
    corrections: list[str] = []
    got_lang = str(rec.get("publication_language") or "").strip()
    exp_lang = snapshot["publication_language"]
    if got_lang and exp_lang and got_lang.lower() != exp_lang.lower():
        audit["language_errors"].append(f"{rec_label}:lang_mismatch(got={got_lang},expected={exp_lang})")
        corrections.append(f"publication_language_locked:{got_lang}->{exp_lang}")

    got_country = str(rec.get("publisher_country") or "").strip()
    exp_country = snapshot["publisher_country"]
    if got_country and exp_country and got_country.lower() != exp_country.lower():
        audit["geographic_errors"].append(
            f"{rec_label}:publisher_country_mismatch(got={got_country},expected={exp_country})"
        )
        corrections.append(f"publisher_country_locked:{got_country}->{exp_country}")

    grounded_geo, quarantined_geo, geo_errs, pub_country_flags = evaluate_geographic_grounding(
        rec.get("geographic_relevance"),
        cand,
        guardrails=cfg,
    )
    for ge in geo_errs:
        audit["geographic_errors"].append(f"{rec_label}:{ge}")
        rejection_reasons.append(f"geographic_grounding_error:{ge}")
    for pf in pub_country_flags:
        audit["geographic_errors"].append(f"{rec_label}:{pf}")
        rejection_reasons.append(pf)

    model_orig_title = str(rec.get("original_title") or "").strip()
    model_norm_title = str(rec.get("normalized_title") or "").strip()
    if model_orig_title and normalize_space(model_orig_title) != normalize_space(snapshot["original_title"]):
        audit["provenance_corrections"].append(
            f"{rec_label}:title_locked_to_input(model_norm={model_orig_title[:60]})"
        )
        corrections.append("original_title_restored_from_input")
    normalized_title = model_norm_title
    if not normalized_title and model_orig_title and model_orig_title != snapshot["original_title"]:
        normalized_title = model_orig_title

    exp_date = str(cand.get("publication_date_from_page") or "").strip()
    got_date = str(rec.get("publication_date") or "").strip()
    gdelt_seen = snapshot["gdelt_seen_date"]
    if got_date:
        if exp_date:
            if got_date != exp_date and not exp_date.startswith(got_date[:10]):
                audit["provenance_corrections"].append(
                    f"{rec_label}:date_locked(got={got_date},expected={exp_date})"
                )
                corrections.append("publication_date_restored_from_input")
        else:
            if got_date != "Belirlenemedi" or (gdelt_seen and gdelt_seen[:8] in got_date.replace("-", "")):
                audit["provenance_corrections"].append(
                    f"{rec_label}:date_locked_Belirlenemedi(got={got_date})"
                )
                corrections.append("publication_date_locked_to_Belirlenemedi")

    final_event_date, model_event_date, event_date_corrs, event_date_flags = validate_event_date_provenance(
        rec.get("event_date"),
        cand,
    )
    for edc in event_date_corrs:
        audit["provenance_corrections"].append(f"{rec_label}:{edc}")
        corrections.append(edc)
    review_flags.extend(event_date_flags)

    # Thesis relevance tier extraction and deterministic guardrail
    inferred_tier, tier_ok = infer_thesis_relevance_tier(rec, guardrails=cfg)
    if not tier_ok and str(rec.get("thesis_relevance_tier") or "").strip():
        audit["relevance_overclaim_warnings"].append(f"{rec_label}:invalid_relevance_tier:{inferred_tier}")
        inferred_tier = "Background"
    enforced_tier, tier_warnings, guardrail_note = evaluate_thesis_relevance_guardrail(
        cand, inferred_tier, guardrails=cfg
    )
    for tw in tier_warnings:
        audit["relevance_overclaim_warnings"].append(f"{rec_label}:{tw}({cid_or_url})")

    raw_relevance_text = str(rec.get("thesis_relevance") or "").strip()
    aligned_relevance_text = align_relevance_explanation(
        raw_relevance_text,
        inferred_tier,
        enforced_tier,
        guardrail_note,
        guardrails=cfg,
    )

    if rejection_reasons:
        return None, rejection_reasons

    dedup_review_flags = list(dict.fromkeys(review_flags))
    if dedup_review_flags:
        audit["review_flagged_records"].append(f"{rec_label}:{cid_or_url}:{','.join(dedup_review_flags)}")

    locked_record = {
        "batch_index": batch_index,
        "candidate_id": snapshot["candidate_id"],
        "original_url": snapshot["original_url"],
        "final_url": snapshot["final_url"],
        "original_title": snapshot["original_title"],
        "normalized_title": normalized_title,
        "page_title_from_input": snapshot["page_title_from_input"],
        "publisher": snapshot["publisher_from_page"] or str(rec.get("publisher") or "").strip() or snapshot["publisher_domain"],
        "publisher_domain": snapshot["publisher_domain"],
        "publisher_from_page": snapshot["publisher_from_page"],
        "publisher_country": snapshot["publisher_country"],
        "publication_language": snapshot["publication_language"],
        "publication_date": snapshot["publication_date"],
        "gdelt_seen_date": snapshot["gdelt_seen_date"],
        "discovery_category": snapshot["discovery_category"],
        "event_date": final_event_date,
        "event_date_model": model_event_date,
        "source_type": got_type,
        "is_primary_official_document": is_primary,
        "geographic_relevance": grounded_geo or list(rec.get("geographic_relevance") or []),
        "inspection_state": snapshot["inspection_state"],
        "page_access_status": snapshot["page_access_status"],
        "page_access_verification_status": snapshot["page_access_verification_status"],
        "factual_claim_verification_status": cfg.factual_claim_verification_default,
        "verification_status": snapshot["page_access_verification_status"],
        "needs_review": bool(dedup_review_flags),
        "review_flags": dedup_review_flags,
        "content_summary": str(rec.get("content_summary") or "").strip(),
        "thesis_relevance_tier_model": inferred_tier,
        "thesis_relevance_tier": enforced_tier,
        "thesis_relevance_tier_tr": cfg.relevance_tier_labels_tr.get(enforced_tier, enforced_tier),
        "thesis_relevance": aligned_relevance_text,
        "thesis_relevance_model": raw_relevance_text,
        "relevance_guardrail_note": guardrail_note,
        "reliability_notes": str(rec.get("reliability_notes") or "").strip(),
        "provenance_corrections": corrections,
    }
    return locked_record, []


def validate_structured_batch(
    raw_content: str,
    finish_reason: str,
    batch_candidates: Sequence[dict[str, Any]],
    batch_index: int = 1,
    allow_legacy_url_lookup: bool = False,
    *,
    guardrails: GuardrailsConfig | None = None,
) -> dict[str, Any]:
    """Validate one structured JSON batch using deterministic candidate_id lookup (never guessing)."""
    cfg = resolve_guardrails(guardrails)
    norm_finish = str(finish_reason or "").strip().lower()
    audit: dict[str, Any] = {
        "batch_index": batch_index,
        "malformed_json": False,
        "finish_reason": finish_reason,
        "truncated": norm_finish != "stop",
        "expected_candidate_count": len(batch_candidates),
        "returned_record_count": 0,
        "missing_top_fields": [],
        "missing_record_fields": [],
        "candidate_id_errors": [],
        "missing_candidate_ids": [],
        "duplicate_candidate_ids": [],
        "url_provenance_errors": [],
        "missing_input_urls": [],
        "duplicate_output_urls": [],
        "verification_errors": [],
        "contradictory_summary_flags": [],
        "review_flagged_records": [],
        "headline_only_inference_warnings": [],
        "language_errors": [],
        "geographic_errors": [],
        "source_type_errors": [],
        "provenance_corrections": [],
        "relevance_overclaim_warnings": [],
        "total_error_count": 0,
        "validation_passed": False,
    }

    try:
        parsed = json.loads(raw_content)
    except ValueError as exc:
        audit["malformed_json"] = True
        audit["json_error"] = str(exc)
        audit["total_error_count"] = 1
        rejected = [
            make_non_valid_entry(cand, batch_index, [f"malformed_batch_json:{exc}"], guardrails=cfg)
            for cand in batch_candidates
        ]
        return {
            "parsed": None,
            "audit": audit,
            "validated_records": [],
            "rejected_or_incomplete_records": rejected,
            "fabricated_outputs": [],
        }

    if not isinstance(parsed, dict):
        audit["malformed_json"] = True
        audit["json_error"] = "Top-level JSON value is not an object"
        audit["total_error_count"] = 1
        rejected = [
            make_non_valid_entry(cand, batch_index, ["top_level_json_not_object"], guardrails=cfg)
            for cand in batch_candidates
        ]
        return {
            "parsed": None,
            "audit": audit,
            "validated_records": [],
            "rejected_or_incomplete_records": rejected,
            "fabricated_outputs": [],
        }

    for field_name in cfg.required_top_fields:
        if field_name not in parsed or parsed[field_name] in (None, ""):
            audit["missing_top_fields"].append(field_name)
    if (
        ("top_5_valuable_candidate_ids" not in parsed or parsed.get("top_5_valuable_candidate_ids") is None)
        and ("top_5_valuable_urls" not in parsed or parsed.get("top_5_valuable_urls") is None)
    ):
        audit["missing_top_fields"].append("top_5_valuable_candidate_ids")

    found_urls, unmatched_urls = audit_urls(raw_content, batch_candidates)
    audit["urls_emitted_count"] = len(found_urls)
    if unmatched_urls:
        audit["url_provenance_errors"].extend([f"unmatched_url:{u}" for u in unmatched_urls])

    cand_by_id = {
        str(c.get("candidate_id") or "").strip(): idx
        for idx, c in enumerate(batch_candidates)
        if str(c.get("candidate_id") or "").strip()
    }
    url_lookup = build_url_lookup(batch_candidates)
    records = parsed.get("records")
    if not isinstance(records, list):
        audit["missing_top_fields"].append("records(not_a_list)")
        records = []

    audit["returned_record_count"] = len(records)
    handled_indices: set[int] = set()
    validated_records: list[dict[str, Any]] = []
    rejected_records: list[dict[str, Any]] = []
    fabricated_outputs: list[dict[str, Any]] = []

    for r_pos, rec in enumerate(records, start=1):
        rec_label = f"b{batch_index}_r{r_pos}"
        if not isinstance(rec, dict):
            audit["missing_record_fields"].append(f"{rec_label}:not_an_object")
            fabricated_outputs.append({"label": rec_label, "reason": "record_not_an_object", "raw": rec})
            continue

        raw_cid = rec.get("candidate_id")
        raw_url = str(rec.get("original_url") or "").strip()
        cand_idx: int | None = None

        if allow_legacy_url_lookup and raw_cid is None:
            cand_idx = url_lookup.get(raw_url)
            if cand_idx is None:
                cand_idx = url_lookup.get(raw_url.rstrip("/"))
            if cand_idx is None:
                audit["url_provenance_errors"].append(f"{rec_label}:unknown_original_url:{raw_url}")
                fabricated_outputs.append({"label": rec_label, "reason": "unknown_original_url", "original_url": raw_url})
                continue
        else:
            if not isinstance(raw_cid, str) or not raw_cid.strip():
                audit["candidate_id_errors"].append(f"{rec_label}:missing_or_invalid_candidate_id:{raw_cid}")
                fabricated_outputs.append({"label": rec_label, "reason": "missing_or_invalid_candidate_id", "candidate_id": raw_cid})
                continue
            cid = raw_cid.strip()
            if cid not in cand_by_id:
                audit["candidate_id_errors"].append(f"{rec_label}:unknown_candidate_id:{cid}")
                fabricated_outputs.append({"label": rec_label, "reason": "unknown_candidate_id", "candidate_id": cid})
                continue
            cand_idx = cand_by_id[cid]

        cand = batch_candidates[cand_idx]
        cand_cid = str(cand.get("candidate_id") or "").strip()
        if cand_idx in handled_indices:
            if cand_cid and not (allow_legacy_url_lookup and raw_cid is None):
                audit["duplicate_candidate_ids"].append(cand_cid)
                fabricated_outputs.append({"label": rec_label, "reason": "duplicate_candidate_id", "candidate_id": cand_cid})
            else:
                audit["duplicate_output_urls"].append(str(cand.get("url") or ""))
                fabricated_outputs.append({"label": rec_label, "reason": "duplicate_output_url", "original_url": raw_url})
            continue

        # Cross-field provenance mismatch check: reject instead of silently trusting contradictory metadata.
        if raw_url and not (allow_legacy_url_lookup and raw_cid is None):
            allowed_urls = {
                str(cand.get("url") or "").strip(),
                str(cand.get("url") or "").strip().rstrip("/"),
                str(cand.get("final_url") or "").strip(),
                str(cand.get("final_url") or "").strip().rstrip("/"),
            }
            allowed_urls.discard("")
            if raw_url not in allowed_urls and raw_url.rstrip("/") not in allowed_urls:
                handled_indices.add(cand_idx)
                audit["url_provenance_errors"].append(f"{rec_label}:mismatched_url_for_{cand_cid}:{raw_url}")
                rejected_records.append(
                    make_non_valid_entry(
                        cand, batch_index, [f"url_mismatch_for_{cand_cid}:{raw_url}"], raw_model_record=rec, guardrails=cfg
                    )
                )
                continue

        got_domain = str(rec.get("publisher_domain") or "").strip().lower()
        exp_domain = str(cand.get("domain") or "").strip().lower()
        if got_domain and exp_domain and got_domain != exp_domain:
            handled_indices.add(cand_idx)
            audit["candidate_id_errors"].append(f"{rec_label}:mismatched_domain_for_{cand_cid}:{got_domain}")
            rejected_records.append(
                make_non_valid_entry(
                    cand, batch_index, [f"domain_mismatch_for_{cand_cid}:{got_domain}"], raw_model_record=rec, guardrails=cfg
                )
            )
            continue

        handled_indices.add(cand_idx)
        locked_rec, rejection_reasons = lock_and_validate_record(
            rec, cand, rec_label, batch_index, audit, allow_legacy_url_lookup=allow_legacy_url_lookup, guardrails=cfg
        )
        if locked_rec is not None:
            validated_records.append(locked_rec)
        else:
            rejected_records.append(
                make_non_valid_entry(cand, batch_index, rejection_reasons, raw_model_record=rec, guardrails=cfg)
            )

    for idx, cand in enumerate(batch_candidates):
        if idx not in handled_indices:
            missing_cid = str(cand.get("candidate_id") or "").strip()
            missing_url = str(cand.get("url") or "").strip()
            if missing_cid:
                audit["missing_candidate_ids"].append(missing_cid)
            audit["missing_input_urls"].append(missing_url)
            rejected_records.append(
                make_non_valid_entry(cand, batch_index, [f"omitted_by_model_in_batch_{batch_index}"], guardrails=cfg)
            )

    top_cids = parsed.get("top_5_valuable_candidate_ids")
    if isinstance(top_cids, list):
        for item in top_cids:
            scid = str(item or "").strip()
            if not isinstance(item, str) or not scid or scid not in cand_by_id:
                audit["candidate_id_errors"].append(f"top_5_unknown_candidate_id:{item}")

    top5 = parsed.get("top_5_valuable_urls")
    if isinstance(top5, list):
        for u in top5:
            su = str(u).strip()
            if su and su not in url_lookup and su.rstrip("/") not in url_lookup:
                audit["url_provenance_errors"].append(f"top_5_unknown_url:{su}")

    hard_error_buckets = (
        "missing_top_fields",
        "missing_record_fields",
        "candidate_id_errors",
        "missing_candidate_ids",
        "duplicate_candidate_ids",
        "url_provenance_errors",
        "missing_input_urls",
        "duplicate_output_urls",
        "verification_errors",
        "headline_only_inference_warnings",
        "language_errors",
        "geographic_errors",
        "source_type_errors",
    )
    total_errs = sum(len(audit[b]) for b in hard_error_buckets) + (1 if audit["truncated"] else 0)
    audit["total_error_count"] = total_errs
    audit["validation_passed"] = (not audit["malformed_json"]) and (total_errs == 0)

    return {
        "parsed": parsed,
        "audit": audit,
        "validated_records": validated_records,
        "rejected_or_incomplete_records": rejected_records,
        "fabricated_outputs": fabricated_outputs,
    }


__all__ = [
    "assign_candidate_ids",
    "audit_urls",
    "build_input_snapshot",
    "build_url_lookup",
    "lock_and_validate_record",
    "make_non_valid_entry",
    "validate_structured_batch",
]
