"""Zero-discard candidate accounting and consolidated dataset synthesis."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..config_loader import GuardrailsConfig
from .guardrails import resolve_guardrails


def compute_accounting_summary(
    selected_candidates: Sequence[dict[str, Any]],
    validated_records: Sequence[dict[str, Any]],
    rejected_records: Sequence[dict[str, Any]],
    unprocessed_records: Sequence[dict[str, Any]],
    *,
    parsed_record_count: int | None = None,
) -> dict[str, Any]:
    total_input = len(selected_candidates)
    all_accounted = list(validated_records) + list(rejected_records) + list(unprocessed_records)
    val_urls = [r["original_url"] for r in all_accounted]
    val_cids = [r.get("candidate_id", "") for r in all_accounted]
    input_urls = [str(c.get("url") or "").strip() for c in selected_candidates]
    input_cids = [str(c.get("candidate_id") or "").strip() for c in selected_candidates]
    url_match = (
        len(val_urls) == total_input
        and len(set(val_urls)) == len(set(input_urls))
        and set(val_urls) == set(input_urls)
    )
    cid_match = (
        all(bool(c) for c in val_cids)
        and len(set(val_cids)) == len(set(input_cids))
        and set(val_cids) == set(input_cids)
    )
    review_req_count = sum(1 for r in validated_records if r.get("needs_review"))
    clean_val_count = len(validated_records) - review_req_count
    unresolved_hard = sum(
        1
        for r in rejected_records
        if r.get("hard_errors") or r.get("quarantined_geographic_claims")
    )
    resolved_parsed = (
        int(parsed_record_count)
        if parsed_record_count is not None
        else len(validated_records) + sum(1 for r in rejected_records if r.get("raw_model_record") is not None)
    )
    return {
        "total_input_candidates": total_input,
        "parsed_record_count": resolved_parsed,
        "validated_count": len(validated_records),
        "clean_validated_count": clean_val_count,
        "review_required_count": review_req_count,
        "rejected_or_incomplete_count": len(rejected_records),
        "unresolved_hard_error_count": unresolved_hard,
        "unprocessed_count": len(unprocessed_records),
        "accounted_total": len(all_accounted),
        "accounting_check_passed": url_match and cid_match,
    }


def synthesize_consolidated_output(
    selected_candidates: list[dict[str, Any]],
    batch_outcomes: list[dict[str, Any]],
    validated_records: list[dict[str, Any]],
    rejected_records: list[dict[str, Any]],
    unprocessed_records: list[dict[str, Any]],
    fabricated_outputs: list[dict[str, Any]],
    meta_info: dict[str, Any],
    *,
    guardrails: GuardrailsConfig | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Aggregate per-batch outputs into one audited dataset without extra LLM calls."""
    cfg = resolve_guardrails(guardrails)
    tier_counts = {tier: 0 for tier in cfg.allowed_relevance_tiers}
    access_counts = {"Partially verified": 0, "Not verified": 0}
    inspection_counts = {"inspected": 0, "not_inspected": 0, "inaccessible": 0}
    official_count = 0
    provenance_correction_count = 0
    relevance_downgrade_count = 0
    review_flagged_count = 0
    contradictory_summary_flag_count = 0

    for rec in validated_records:
        tier = rec["thesis_relevance_tier"]
        tier_counts[tier] = tier_counts.get(tier, 0) + 1
        acc = rec["page_access_verification_status"]
        access_counts[acc] = access_counts.get(acc, 0) + 1
        insp = str(rec.get("inspection_state") or "not_inspected").strip()
        if insp not in inspection_counts:
            insp = "not_inspected"
        inspection_counts[insp] += 1
        if rec.get("is_primary_official_document") is True:
            official_count += 1
        if rec.get("provenance_corrections"):
            provenance_correction_count += len(rec["provenance_corrections"])
        if rec.get("thesis_relevance_tier_model") != rec.get("thesis_relevance_tier"):
            relevance_downgrade_count += 1
        if rec.get("needs_review"):
            review_flagged_count += 1
        for rf in rec.get("review_flags") or []:
            if "contradicts" in rf or "underclaimed" in rf or "misdescribed" in rf:
                contradictory_summary_flag_count += 1

    single_parsed = batch_outcomes[0].get("parsed") if len(batch_outcomes) == 1 else None
    batch_exec_notes = [
        str(b["parsed"].get("executive_summary") or "").strip()
        for b in batch_outcomes
        if isinstance(b.get("parsed"), dict) and b["parsed"].get("executive_summary")
    ]
    if single_parsed and single_parsed.get("executive_summary"):
        raw_model_exec_summary = str(single_parsed["executive_summary"]).strip()
    elif batch_exec_notes:
        raw_model_exec_summary = " | ".join(batch_exec_notes)
    else:
        raw_model_exec_summary = ""

    parsed_count = sum(int(b.get("audit", {}).get("returned_record_count", 0)) for b in batch_outcomes)
    accounting = compute_accounting_summary(
        selected_candidates,
        validated_records,
        rejected_records,
        unprocessed_records,
        parsed_record_count=parsed_count,
    )

    mode_prefix = (
        "Çevrimdışı tekrar doğrulama özeti (0 ek API maliyeti): "
        if meta_info.get("execution_mode") == "offline_replay"
        else ""
    )
    exec_summary = (
        f"{mode_prefix}Toplam {len(selected_candidates)} aday kaydın {accounting['parsed_record_count']} tanesi model çıktısından ayrıştırıldı; "
        f"{len(validated_records)} adedi doğrulamadan geçti "
        f"(temiz={accounting['clean_validated_count']}, inceleme_gerekli={accounting['review_required_count']}; "
        f"Doğrudan/Direct: {tier_counts.get('Direct', 0)}, Dolaylı/Indirect: {tier_counts.get('Indirect', 0)}, "
        f"Arka plan/Background: {tier_counts.get('Background', 0)}, İlgisiz/Irrelevant: {tier_counts.get('Irrelevant', 0)}); "
        f"{len(rejected_records)} kayıt reddedildi/eksik işaretlendi "
        f"(çözülmemiş_hard_hata={accounting['unresolved_hard_error_count']}), "
        f"{len(unprocessed_records)} kayıt işlenmeden ayrıldı. "
        f"Sayfa denetim durumu: inspected={inspection_counts['inspected']}, "
        f"not_inspected={inspection_counts['not_inspected']}, inaccessible={inspection_counts['inaccessible']}. "
        f"Sayfa erişim doğrulaması {access_counts['Partially verified']} kayıtta 'Partially verified', "
        f"{access_counts['Not verified']} kayıtta 'Not verified' düzeyindedir; "
        f"hiçbir kayıt Antigravity birincil incelemesi olmadan 'Verified' sayılmamıştır."
    )

    top_map_by_url = {r["original_url"]: r for r in validated_records}
    top_map_by_cid = {r["candidate_id"]: r for r in validated_records if r.get("candidate_id")}
    raw_top_urls: list[str] = []
    for b in batch_outcomes:
        parsed = b.get("parsed") or {}
        for item in parsed.get("top_5_valuable_candidate_ids") or []:
            scid = str(item or "").strip()
            if scid in top_map_by_cid:
                mapped_url = top_map_by_cid[scid]["original_url"]
                if mapped_url not in raw_top_urls:
                    raw_top_urls.append(mapped_url)
        for u in parsed.get("top_5_valuable_urls") or []:
            su = str(u).strip()
            if su in top_map_by_url and su not in raw_top_urls:
                raw_top_urls.append(su)
    tier_priority = {"Direct": 0, "Indirect": 1, "Background": 2, "Irrelevant": 3}
    ver_priority = {"Partially verified": 0, "Not verified": 1}
    ranked_top = sorted(
        raw_top_urls,
        key=lambda u: (
            tier_priority.get(top_map_by_url[u]["thesis_relevance_tier"], 9),
            ver_priority.get(top_map_by_url[u]["page_access_verification_status"], 9),
        ),
    )[:5]
    ranked_top_cids = [top_map_by_url[u]["candidate_id"] for u in ranked_top]

    questions: list[str] = []
    priorities: list[str] = []
    for b in batch_outcomes:
        parsed = b.get("parsed") or {}
        for q in parsed.get("research_questions") or []:
            sq = str(q).strip()
            if sq and sq not in questions:
                questions.append(sq)
        for p in parsed.get("verification_priorities") or []:
            sp = str(p).strip()
            if sp and sp not in priorities:
                priorities.append(sp)

    official_gap_note = (
        str(single_parsed.get("official_document_gap_note")).strip()
        if single_parsed and single_parsed.get("official_document_gap_note")
        else (
            f"Havuzda resmî birincil belge sayısı `{official_count}` olarak tespit edilmiştir. "
            "Estonya/Letonya parlamento (Riigikogu, Saeima), bakanlık ve resmî mevzuat portalları "
            "(riigiteataja.ee, likumi.lv) haricî resmî doğrulama ile tamamlanmalıdır."
        )
    )

    schema_ver = str(meta_info.get("schema_version") or "mistral_osint_v3_candidate_id")
    consolidated = {
        "schema_version": schema_ver,
        "meta": meta_info,
        "accounting": accounting,
        "summary_counts": {
            "relevance_tiers": tier_counts,
            "page_access_verification_statuses": access_counts,
            "inspection_states": inspection_counts,
            "primary_official_documents": official_count,
            "provenance_corrections_applied": provenance_correction_count,
            "relevance_overclaims_downgraded": relevance_downgrade_count,
            "review_flagged_records": review_flagged_count,
            "contradictory_summary_flags": contradictory_summary_flag_count,
        },
        "executive_summary": exec_summary,
        "model_raw_executive_summary": raw_model_exec_summary,
        "batch_executive_notes": batch_exec_notes,
        "official_document_gap_note": official_gap_note,
        "validated_records": validated_records,
        "rejected_or_incomplete_records": rejected_records,
        "unprocessed_records": unprocessed_records,
        "fabricated_outputs_excluded": fabricated_outputs,
        "top_5_valuable_candidate_ids": ranked_top_cids,
        "top_5_valuable_urls": ranked_top,
        "research_questions": questions[:6],
        "verification_priorities": priorities[:8],
    }

    batch_audits = [b["audit"] for b in batch_outcomes]
    consolidated_audit = {
        "meta": meta_info,
        "accounting": accounting,
        "summary_counts": consolidated["summary_counts"],
        "total_batches_planned": meta_info.get("planned_batch_count", len(batch_outcomes)),
        "total_batches_executed": len(batch_outcomes),
        "completed_batches": meta_info.get("completed_batches", [b["audit"]["batch_index"] for b in batch_outcomes]),
        "unprocessed_batches": meta_info.get("unprocessed_batches", []),
        "batches_passed": sum(1 for a in batch_audits if a.get("validation_passed")),
        "batches_with_issues": sum(1 for a in batch_audits if not a.get("validation_passed")),
        "total_hard_errors": sum(int(a.get("total_error_count", 0)) for a in batch_audits),
        "total_provenance_corrections": provenance_correction_count,
        "total_relevance_downgrades": relevance_downgrade_count,
        "total_review_flagged_records": review_flagged_count,
        "total_contradictory_summary_flags": contradictory_summary_flag_count,
        "fabricated_output_count": len(fabricated_outputs),
        "batch_audits": batch_audits,
    }
    return consolidated, consolidated_audit
