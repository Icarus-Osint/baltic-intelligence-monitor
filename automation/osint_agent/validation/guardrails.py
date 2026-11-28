"""Deterministic research integrity guardrails shared across all LLM providers."""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from ..config import load_settings
from ..config_loader import GuardrailsConfig, load_guardrails_config
from ..models import CandidateRecord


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


def _normalize_unicode_text(text: Any) -> str:
    return unicodedata.normalize("NFC", str(text or "")).strip()


def _matches_alias_token(entry_norm: str, alias: str) -> bool:
    return bool(re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", entry_norm, re.UNICODE))


def check_geographic_grounding(
    geo_list: Any,
    cand: dict[str, Any],
    *,
    guardrails: GuardrailsConfig | None = None,
) -> list[str]:
    """Reject ungrounded country claims when article title/page text lack evidence (excludes publisher country)."""
    cfg = resolve_guardrails(guardrails)
    errors: list[str] = []
    if not isinstance(geo_list, list) or not geo_list:
        return ["missing_or_empty_geographic_relevance"]

    haystack = _normalize_unicode_text(" ".join([
        str(cand.get("title") or ""),
        str(cand.get("page_title") or ""),
        str(cand.get("page_text_excerpt") or ""),
    ])).casefold()

    alias_map = cfg.geographic_canonical_aliases
    evidence_patterns = cfg.geographic_evidence_patterns
    for entry in geo_list:
        entry_norm = _normalize_unicode_text(entry).casefold()
        checked_canonicals: set[str] = set()
        for alias, canonical in alias_map.items():
            if canonical in checked_canonicals or canonical not in evidence_patterns:
                continue
            if _matches_alias_token(entry_norm, alias):
                checked_canonicals.add(canonical)
                if not evidence_patterns[canonical].search(haystack):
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
    """Enforce evidence-based relevance tiers; prevent overclaims from country mentions or uninspected pages."""
    cfg = resolve_guardrails(guardrails)
    warnings: list[str] = []
    title_text = _normalize_unicode_text(" ".join([
        str(cand.get("title") or ""),
        str(cand.get("page_title") or ""),
    ]))
    excerpt_text = _normalize_unicode_text(cand.get("page_text_excerpt") or "")
    full_text = f"{title_text} {excerpt_text}".strip()
    explicit_state = str(cand.get("inspection_state") or "").strip()
    inferred_state = explicit_state or CandidateRecord.from_dict(cand).inspection_state

    has_ee_lv = bool(cfg.estonia_latvia_evidence_re.search(full_text))
    has_policy = bool(cfg.derussification_policy_evidence_re.search(full_text))
    has_comp = bool(cfg.comparative_context_evidence_re.search(full_text))
    has_excerpt = bool(excerpt_text)

    if raw_tier != "Direct":
        if raw_tier == "Indirect" and not has_comp and not (has_ee_lv and has_policy):
            warnings.append("ungrounded_indirect_without_comparative_evidence")
        return raw_tier, warnings, ""

    if has_ee_lv and has_policy:
        if explicit_state == "not_inspected" or (not has_excerpt and inferred_state == "not_inspected"):
            note = (
                "Başlık düzeyinde Estonya/Letonya de-Rusifikasyon/dil politikası sinyali var; "
                "ancak sayfa henüz otomatik incelenmediği (`not_inspected`) için muhafazakâr olarak `Indirect` düzeyinde tutuldu."
            )
            warnings.append("uninspected_direct_capped_to_indirect")
            return "Indirect", warnings, note
        if not has_excerpt:
            note = (
                "Başlık düzeyinde Estonya/Letonya de-Rusifikasyon sinyali var; "
                "ancak sayfa metni doğrulanamadığı için muhafazakâr olarak `Indirect` düzeyinde tutuldu."
            )
            warnings.append("no_excerpt_direct_capped_to_indirect")
            return "Indirect", warnings, note
        return "Direct", warnings, ""

    # Country mention alone without policy evidence cannot earn Direct or Indirect (unless comparative context exists).
    downgraded_tier = "Indirect" if has_comp else "Background"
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


_UNINSPECTED_NOT_INSPECTED_OK_RE = re.compile(
    r"(henüz\s+(?:otomatik\s+)?incelenmed|otomatik\s+(?:olarak\s+)?incelenmed|incelenmedi|"
    r"denetim\s+sınır|not\s+(?:yet\s+)?inspected|beyond\s+inspection\s+limit)",
    re.IGNORECASE | re.UNICODE,
)
_FALSE_INACCESSIBLE_CLAIM_RE = re.compile(
    r"(sayfa içeriğine.*erişil|içeriğe.*erişil|otomatik erişilemedi|erişilemiyor|"
    r"sayfa açılmadı|content could not be accessed|could not be accessed|access failed|"
    r"inaccessible|HTTP\s+403|HTTP\s+404|timed\s*out|timeout)",
    re.IGNORECASE | re.UNICODE,
)


def check_access_narrative_consistency(
    cand: dict[str, Any],
    rec: dict[str, Any],
    rec_label: str,
    cid_or_url: str,
    audit: dict[str, Any],
    *,
    guardrails: GuardrailsConfig | None = None,
) -> list[str]:
    """Detect contradictions between recorded input inspection_state/page access and model narrative."""
    cfg = resolve_guardrails(guardrails)
    flags: list[str] = []
    inspection_state = CandidateRecord.from_dict(cand).inspection_state
    has_extracted_text = expected_page_access_verification_status(cand) == "Partially verified"
    summary_text = _normalize_unicode_text(rec.get("content_summary") or "")
    narrative_text = _normalize_unicode_text(
        f"{rec.get('thesis_relevance') or ''} {rec.get('reliability_notes') or ''}"
    )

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

    if inspection_state == "not_inspected":
        has_not_inspected_phrase = bool(_UNINSPECTED_NOT_INSPECTED_OK_RE.search(summary_text))
        has_false_inaccessible = bool(_FALSE_INACCESSIBLE_CLAIM_RE.search(summary_text))
        if has_false_inaccessible and not has_not_inspected_phrase:
            flags.append("uninspected_misdescribed_as_inaccessible")
            audit["contradictory_summary_flags"].append(
                f"{rec_label}:uninspected_misdescribed_as_inaccessible({cid_or_url})"
            )
            return flags
        summary_low = summary_text.casefold()
        if not has_not_inspected_phrase and not any(
            kw in summary_low for kw in ("başlık", "headline", "incelenmed", "denetim", "not inspected")
        ):
            flags.append("missing_uninspected_content_disclaimer")
            audit["headline_only_inference_warnings"].append(
                f"{rec_label}:missing_uninspected_content_disclaimer({cid_or_url})"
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
