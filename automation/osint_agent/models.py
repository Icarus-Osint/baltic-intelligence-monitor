"""Unified CandidateRecord data contract with backward compatibility for legacy 7/15-field records."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urlparse

from .url_utils import normalize_url_for_comparison

ALLOWED_INSPECTION_STATES: frozenset[str] = frozenset({
    "not_inspected",
    "inaccessible",
    "inspected",
})

NOT_INSPECTED_STATUS = "Not inspected"
NOT_INSPECTED_BEYOND_LIMIT_STATUS = "Not inspected (beyond inspection limit)"
DEFAULT_AUTOMATED_CHECK_NOTE = "Not independently verified; Antigravity must inspect the original page."


def _infer_inspection_state(raw_state: Any, page_access_status: str) -> str:
    access = (page_access_status or "").strip()
    if not access or access.lower().startswith("not inspected"):
        inferred = "not_inspected"
    elif "HTTP 200" in access or access.startswith("Accessible"):
        inferred = "inspected"
    else:
        inferred = "inaccessible"

    state_str = str(raw_state or "").strip()
    if state_str in ALLOWED_INSPECTION_STATES:
        if state_str == "not_inspected" and inferred != "not_inspected":
            return inferred
        return state_str
    return inferred


@dataclass
class CandidateRecord:
    """Consistent representation for every discovered OSINT candidate across all stages."""

    title: str = ""
    url: str = ""
    normalized_url: str = ""
    domain: str = ""
    language: str = "Unknown"
    source_country: str = "Unknown"
    gdelt_seen_date: str = ""
    discovery_category: str = ""
    candidate_id: str = ""
    inspection_state: str = "not_inspected"
    page_access_status: str = NOT_INSPECTED_STATUS
    page_title: str = ""
    publisher_from_page: str = ""
    publication_date_from_page: str = ""
    page_text_excerpt: str = ""
    automated_check_note: str = DEFAULT_AUTOMATED_CHECK_NOTE
    final_url: str = ""
    http_status: int | None = None
    extra_fields: dict[str, Any] = field(default_factory=dict)

    _KNOWN_FIELDS = frozenset({
        "title",
        "url",
        "normalized_url",
        "domain",
        "language",
        "source_country",
        "gdelt_seen_date",
        "discovery_category",
        "candidate_id",
        "inspection_state",
        "page_access_status",
        "page_title",
        "publisher_from_page",
        "publication_date_from_page",
        "page_text_excerpt",
        "automated_check_note",
        "final_url",
        "http_status",
        "extra_fields",
    })

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | CandidateRecord) -> CandidateRecord:
        if isinstance(raw, cls):
            return cls.from_dict(raw.to_dict())

        raw_url = str(raw.get("url") or "").strip()
        norm_url = str(raw.get("normalized_url") or "").strip() or normalize_url_for_comparison(raw_url)
        domain = str(raw.get("domain") or (urlparse(raw_url).netloc if raw_url else "")).strip()

        raw_access = raw.get("page_access_status")
        page_access = str(raw_access).strip() if raw_access is not None and str(raw_access).strip() else NOT_INSPECTED_STATUS
        state = _infer_inspection_state(raw.get("inspection_state"), str(raw_access or ""))

        raw_http = raw.get("http_status")
        http_status: int | None
        if raw_http is None or raw_http == "":
            http_status = None
        else:
            try:
                http_status = int(raw_http)
            except (TypeError, ValueError):
                http_status = None

        extras: dict[str, Any] = {}
        if isinstance(raw.get("extra_fields"), dict):
            extras.update(raw["extra_fields"])
        for k, v in raw.items():
            if k not in cls._KNOWN_FIELDS:
                extras[k] = v

        return cls(
            title=str(raw.get("title") or "").strip(),
            url=raw_url,
            normalized_url=norm_url,
            domain=domain,
            language=str(raw.get("language") or "Unknown").strip() or "Unknown",
            source_country=str(raw.get("source_country") or "Unknown").strip() or "Unknown",
            gdelt_seen_date=str(raw.get("gdelt_seen_date") or "").strip(),
            discovery_category=str(raw.get("discovery_category") or "").strip(),
            candidate_id=str(raw.get("candidate_id") or "").strip(),
            inspection_state=state,
            page_access_status=page_access,
            page_title=str(raw.get("page_title") or ""),
            publisher_from_page=str(raw.get("publisher_from_page") or ""),
            publication_date_from_page=str(raw.get("publication_date_from_page") or ""),
            page_text_excerpt=str(raw.get("page_text_excerpt") or ""),
            automated_check_note=str(raw.get("automated_check_note") or DEFAULT_AUTOMATED_CHECK_NOTE),
            final_url=str(raw.get("final_url") or ""),
            http_status=http_status,
            extra_fields=extras,
        )

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        extras = dict(payload.pop("extra_fields", {}) or {})
        merged: dict[str, Any] = {}
        # Preserve unknown legacy keys first so core schema fields always remain authoritative.
        for k, v in extras.items():
            if k not in self._KNOWN_FIELDS:
                merged[k] = v
        merged.update(payload)
        return merged


def mark_not_inspected_beyond_limit(record: CandidateRecord | dict[str, Any]) -> CandidateRecord:
    """Populate consistent metadata fields for candidates beyond MAX_PAGES_TO_INSPECT."""
    rec = CandidateRecord.from_dict(record)
    if rec.inspection_state == "not_inspected" and rec.page_access_status == NOT_INSPECTED_STATUS:
        rec.page_access_status = NOT_INSPECTED_BEYOND_LIMIT_STATUS
    return rec


def assign_candidate_ids(candidates: Sequence[CandidateRecord | dict[str, Any]]) -> list[dict[str, Any]]:
    """Assign deterministic, unique C001..CNNN IDs while preserving any already-valid unique IDs."""
    items: list[dict[str, Any]] = [
        c.to_dict() if isinstance(c, CandidateRecord) else dict(c)
        for c in candidates
    ]
    used_ids: set[str] = set()
    assigned: list[dict[str, Any]] = []
    needs_id_indices: list[int] = []

    for idx, copy_item in enumerate(items):
        cid = str(copy_item.get("candidate_id") or "").strip()
        if cid and cid not in used_ids:
            copy_item["candidate_id"] = cid
            used_ids.add(cid)
        else:
            needs_id_indices.append(idx)
        assigned.append(copy_item)

    next_num = 1
    for idx in needs_id_indices:
        while f"C{next_num:03d}" in used_ids:
            next_num += 1
        new_cid = f"C{next_num:03d}"
        assigned[idx]["candidate_id"] = new_cid
        used_ids.add(new_cid)
        next_num += 1

    return assigned
