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


def evaluate_geographic_grounding(
    geo_list: Any,
    cand: dict[str, Any],
    *,
    guardrails: GuardrailsConfig | None = None,
) -> tuple[list[str], list[str], list[str], list[str]]:
    """Partition geographic claims into grounded vs quarantined and flag publisher-country confusion."""
    cfg = resolve_guardrails(guardrails)
    if not isinstance(geo_list, list) or not geo_list:
        return [], [], ["missing_or_empty_geographic_relevance"], []

    haystack = _normalize_unicode_text(" ".join([
        str(cand.get("title") or ""),
        str(cand.get("page_title") or ""),
        str(cand.get("page_text_excerpt") or ""),
    ])).casefold()

    alias_map = cfg.geographic_canonical_aliases
    evidence_patterns = cfg.geographic_evidence_patterns
    src_country_norm = _normalize_unicode_text(cand.get("source_country") or "").casefold()
    src_canonical = alias_map.get(src_country_norm, "") if src_country_norm else ""
    if not src_canonical and src_country_norm:
        for alias, canonical in alias_map.items():
            if _matches_alias_token(src_country_norm, alias):
                src_canonical = canonical
                break

    grounded: list[str] = []
    quarantined: list[str] = []
    errors: list[str] = []
    publisher_country_flags: list[str] = []

    for entry in geo_list:
        entry_str = _normalize_unicode_text(entry)
        entry_norm = entry_str.casefold()
        checked_canonicals: set[str] = set()
        entry_failed = False
        matched_publisher_country = bool(src_country_norm and entry_norm == src_country_norm)
        for alias, canonical in alias_map.items():
            if canonical in checked_canonicals or canonical not in evidence_patterns:
                continue
            if _matches_alias_token(entry_norm, alias):
                checked_canonicals.add(canonical)
                if src_canonical and canonical == src_canonical:
                    matched_publisher_country = True
                if not evidence_patterns[canonical].search(haystack):
                    errors.append(f"ungrounded_country:{entry}")
                    entry_failed = True
        if entry_failed:
            quarantined.append(entry_str)
            if matched_publisher_country:
                publisher_country_flags.append(f"publisher_country_treated_as_article_geography:{entry_str}")
        elif entry_str:
            grounded.append(entry_str)

    return grounded, quarantined, errors, publisher_country_flags


def check_geographic_grounding(
    geo_list: Any,
    cand: dict[str, Any],
    *,
    guardrails: GuardrailsConfig | None = None,
) -> list[str]:
    """Reject ungrounded country claims when article title/page text lack evidence (excludes publisher country)."""
    _, _, errors, _ = evaluate_geographic_grounding(geo_list, cand, guardrails=guardrails)
    return errors


_UNKNOWN_DATE_VALUE_SET: frozenset[str] = frozenset({
    "belirlenemedi",
    "unknown",
    "undated",
    "n/a",
    "belirtilmedi",
    "canlı doğrulanamadı",
    "not verified",
})


def validate_event_date_provenance(
    raw_event_date: Any,
    cand: dict[str, Any],
) -> tuple[str, str, list[str], list[str]]:
    """Reject GDELT seen dates or uninspected dates without textual or page publication evidence."""
    raw_clean = _normalize_unicode_text(raw_event_date) or "Belirlenemedi"
    if raw_clean.casefold() in _UNKNOWN_DATE_VALUE_SET:
        return "Belirlenemedi", raw_clean, [], []

    gdelt_raw = str(cand.get("gdelt_seen_date") or "").strip()
    gdelt_seen_iso = ""
    if len(gdelt_raw) >= 8 and gdelt_raw[:8].isdigit():
        gdelt_seen_iso = f"{gdelt_raw[:4]}-{gdelt_raw[4:6]}-{gdelt_raw[6:8]}"
    else:
        m_seen = re.search(r"(\d{4}-\d{2}-\d{2})", gdelt_raw)
        if m_seen:
            gdelt_seen_iso = m_seen.group(1)

    is_inspected = CandidateRecord.from_dict(cand).inspection_state == "inspected"
    pub_from_page = str(cand.get("publication_date_from_page") or "").strip()
    haystack_raw = " ".join([
        str(cand.get("title") or ""),
        str(cand.get("page_title") or ""),
        str(cand.get("page_text_excerpt") or ""),
    ])

    m_iso = re.match(r"^(\d{4})-(\d{2})-(\d{2})", raw_clean)
    if m_iso:
        yyyy, mm, dd = m_iso.groups()
        iso_str = f"{yyyy}-{mm}-{dd}"
        day_i, mon_i = int(dd), int(mm)
        date_tokens = (
            iso_str,
            f"{dd}.{mm}.{yyyy}",
            f"{day_i}.{mon_i}.{yyyy}",
            f"{dd}/{mm}/{yyyy}",
            f"{day_i}/{mon_i}/{yyyy}",
            f"{yyyy}.{mm}.{dd}",
        )
        has_text_date = any(tok in haystack_raw for tok in date_tokens) or bool(
            re.search(rf"(?<!\d){day_i}\.?\s+[A-Za-zÀ-žА-Яа-я]+\s+{yyyy}(?!\d)", haystack_raw)
        )
        matches_page_pub = is_inspected and bool(pub_from_page) and pub_from_page.startswith(iso_str)
        if has_text_date or matches_page_pub:
            return raw_clean, raw_clean, [], []

        if (not is_inspected) or (gdelt_seen_iso and iso_str == gdelt_seen_iso):
            if gdelt_seen_iso and iso_str == gdelt_seen_iso:
                corr = f"event_date_locked_to_Belirlenemedi(unverified_gdelt_seen_date:{raw_clean})"
            else:
                corr = f"event_date_locked_to_Belirlenemedi(uninspected_no_date_evidence:{raw_clean})"
            return "Belirlenemedi", raw_clean, [corr], ["event_date_inferred_without_evidence"]
        return raw_clean, raw_clean, [], []

    if not is_inspected and raw_clean.casefold() not in haystack_raw.casefold():
        return (
            "Belirlenemedi",
            raw_clean,
            [f"event_date_locked_to_Belirlenemedi(uninspected_no_date_evidence:{raw_clean})"],
            ["event_date_inferred_without_evidence"],
        )
    return raw_clean, raw_clean, [], []


def align_relevance_explanation(
    raw_relevance: str,
    raw_tier: str,
    enforced_tier: str,
    guardrail_note: str,
    *,
    guardrails: GuardrailsConfig | None = None,
) -> str:
    """Ensure final thesis_relevance explanation matches the enforced tier when downgraded."""
    clean_raw = normalize_space(raw_relevance)
    if not enforced_tier or raw_tier == enforced_tier:
        return clean_raw
    cfg = resolve_guardrails(guardrails)
    tier_tr = cfg.relevance_tier_labels_tr.get(enforced_tier, enforced_tier)
    note_part = f" {guardrail_note.strip()}" if guardrail_note.strip() else ""
    return f"Nihai doğrulanmış düzey: {enforced_tier} ({tier_tr}).{note_part} [Modelin özgün gerekçesi ({raw_tier}): {clean_raw}]"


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
