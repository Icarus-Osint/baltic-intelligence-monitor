"""Deterministic research integrity guardrails shared across all LLM providers."""

from __future__ import annotations

import re
from typing import Any

from ..config import load_settings
from ..config_loader import GuardrailsConfig, load_guardrails_config


def resolve_guardrails(guardrails: GuardrailsConfig | None = None) -> GuardrailsConfig:
    """Return an explicit GuardrailsConfig or load it strictly from config/guardrails.json."""
    if guardrails is not None:
        return guardrails
    return load_guardrails_config(load_settings().config_dir)


def normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def expected_page_access_verification_status(cand: dict[str, Any]) -> str:
    """Only HTTP 200 with non-empty inspected excerpt earns Partially verified; never Verified."""
    access = str(cand.get("page_access_status") or "")
    excerpt = str(cand.get("page_text_excerpt") or "").strip()
    if "HTTP 200" in access and len(excerpt) > 0:
        return "Partially verified"
    return "Not verified"


def check_geographic_grounding(geo_list: Any, cand: dict[str, Any]) -> list[str]:
    """Reject ungrounded country claims when title, page excerpt, and country lack evidence."""
    errors: list[str] = []
    if not isinstance(geo_list, list) or not geo_list:
        return ["missing_or_empty_geographic_relevance"]
    haystack = " ".join([
        str(cand.get("title") or ""),
        str(cand.get("page_title") or ""),
        str(cand.get("page_text_excerpt") or ""),
        str(cand.get("source_country") or ""),
    ]).lower()

    country_evidence_patterns = {
        "latvia": r"(latv|letony|riika|riga\b|lettland|łotw|латв)",
        "estonia": r"(eston|eesti|tallinn|estland|narva|эстон)",
        "lithuania": r"(lithuan|lietuv|litvany|litau|lituani|wiln|vilni|litw|литв|kaliningrad)",
    }
    alias_map = {
        "letonya": "latvia",
        "latvia": "latvia",
        "estonia": "estonia",
        "estonya": "estonia",
        "litvanya": "lithuania",
        "lithuania": "lithuania",
    }
    for entry in geo_list:
        low = str(entry).strip().lower()
        for alias, canonical in alias_map.items():
            if alias in low and not re.search(country_evidence_patterns[canonical], haystack):
                errors.append(f"ungrounded_country:{entry}")
    return errors


def infer_thesis_relevance_tier(
    rec: dict[str, Any],
    *,
    guardrails: GuardrailsConfig | None = None,
) -> tuple[str, bool]:
    """Extract canonical relevance tier from explicit field or legacy Turkish text."""
    cfg = resolve_guardrails(guardrails)
    explicit = str(rec.get("thesis_relevance_tier") or "").strip()
    if explicit:
        for allowed in cfg.allowed_relevance_tiers:
            if explicit.lower() == allowed.lower():
                return allowed, True
        return explicit, False

    text = str(rec.get("thesis_relevance") or "").strip().lower()
    if text.startswith("doğrudan") or "doğrudan ilişki" in text[:45] or "direct relevance" in text[:45]:
        return "Direct", True
    if text.startswith("dolaylı") or "dolaylı ilişki" in text[:45] or "indirect relevance" in text[:45]:
        return "Indirect", True
    if text.startswith("arka plan") or "arka plan" in text[:45] or "bağlamsal" in text[:45] or "background" in text[:45]:
        return "Background", True
    if text.startswith("ilgisiz") or "ilgisiz" in text[:45] or "doğrudan ilgili değildir" in text[:65] or "irrelevant" in text[:45]:
        return "Irrelevant", True
    return "Background", False


def evaluate_thesis_relevance_guardrail(
    cand: dict[str, Any],
    raw_tier: str,
    *,
    guardrails: GuardrailsConfig | None = None,
) -> tuple[str, list[str], str]:
    """Prevent Baltic/Lithuania/generic news articles from auto-qualifying as Direct."""
    cfg = resolve_guardrails(guardrails)
    warnings: list[str] = []
    title_text = " ".join([
        str(cand.get("title") or ""),
        str(cand.get("page_title") or ""),
    ])
    full_text = f"{title_text} {cand.get('page_text_excerpt') or ''}"

    has_ee_lv = bool(cfg.estonia_latvia_evidence_re.search(full_text))
    has_policy = bool(cfg.derussification_policy_evidence_re.search(full_text))
    has_comp = bool(cfg.comparative_context_evidence_re.search(full_text))
    has_excerpt = bool(str(cand.get("page_text_excerpt") or "").strip())

    if raw_tier != "Direct":
        if raw_tier == "Indirect" and not has_comp and not (has_ee_lv and has_policy):
            warnings.append("ungrounded_indirect_without_comparative_evidence")
        return raw_tier, warnings, ""

    if has_ee_lv and has_policy:
        if not has_excerpt:
            note = "Başlık düzeyinde doğrudan Estonya/Letonya de-Rusifikasyon sinyali var; ancak sayfa metni doğrulanmadığı için kesinlik içerik incelemesine bağlıdır."
            warnings.append("direct_headline_only_needs_inspection")
            return "Direct", warnings, note
        return "Direct", warnings, ""

    downgraded_tier = "Indirect" if (has_ee_lv or has_comp) else "Background"
    warnings.append(f"baltic_overclaim_prevented:Direct->{downgraded_tier}")
    reason_bits = []
    if not has_ee_lv:
        reason_bits.append("metinde açık Estonya/Letonya odağı bulunamadı")
    if not has_policy:
        reason_bits.append("de-Rusifikasyon/azınlık/dil/eğitim/vatandaşlık/medya/iç politika kanıtı bulunamadı")
    note = (
        f"Deterministik tez koruma kuralı `Direct` etiketini `{downgraded_tier}` düzeyine düşürdü "
        f"({'; '.join(reason_bits)})."
    )
    return downgraded_tier, warnings, note


def is_official_source_domain(
    domain: str,
    *,
    guardrails: GuardrailsConfig | None = None,
) -> bool:
    cfg = resolve_guardrails(guardrails)
    return bool(cfg.official_institution_domain_re.search((domain or "").strip()))


def check_access_narrative_consistency(
    cand: dict[str, Any],
    rec: dict[str, Any],
    rec_label: str,
    cid_or_url: str,
    audit: dict[str, Any],
    *,
    guardrails: GuardrailsConfig | None = None,
) -> list[str]:
    """Detect contradictions between recorded input page access and model summary/narrative."""
    cfg = resolve_guardrails(guardrails)
    flags: list[str] = []
    has_extracted_text = expected_page_access_verification_status(cand) == "Partially verified"
    summary_text = str(rec.get("content_summary") or "")
    narrative_text = f"{rec.get('thesis_relevance') or ''} {rec.get('reliability_notes') or ''}"

    if has_extracted_text:
        if cfg.inaccessible_claim_re.search(summary_text):
            flags.append("summary_contradicts_extracted_page_text")
            audit["contradictory_summary_flags"].append(
                f"{rec_label}:summary_contradicts_extracted_page_text({cid_or_url})"
            )
        elif cfg.inaccessible_claim_re.search(narrative_text):
            flags.append("narrative_contradicts_page_access_evidence")
            audit["contradictory_summary_flags"].append(
                f"{rec_label}:narrative_contradicts_page_access_evidence({cid_or_url})"
            )
        return flags

    summary_low = summary_text.lower()
    if not cfg.inaccessible_claim_re.search(summary_text) and not any(
        kw in summary_low for kw in ("erişil", "alınamad", "mevcut değil", "yok", "incelenemed", "not")
    ):
        flags.append("missing_inaccessible_content_disclaimer")
        audit["headline_only_inference_warnings"].append(
            f"{rec_label}:missing_inaccessible_content_disclaimer({cid_or_url})"
        )
    return flags
