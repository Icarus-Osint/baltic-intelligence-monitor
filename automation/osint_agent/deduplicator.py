"""Explicit normalized-URL deduplication that never discards distinct sources by title."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from .models import CandidateRecord
from .url_utils import normalize_url_for_comparison


@dataclass(frozen=True)
class DuplicateRecord:
    duplicate_candidate_id: str
    duplicate_url: str
    kept_candidate_id: str
    kept_url: str
    normalized_url: str
    discovery_category: str
    title: str
    reason: str = "duplicate_normalized_url"
    domain: str = ""
    language: str = "Unknown"
    source_country: str = "Unknown"
    gdelt_seen_date: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DeduplicationResult:
    unique_candidates: list[CandidateRecord] = field(default_factory=list)
    duplicate_records: list[DuplicateRecord] = field(default_factory=list)
    raw_count: int = 0
    unique_count: int = 0
    duplicate_count: int = 0

    @property
    def accounting_ok(self) -> bool:
        return (self.unique_count + self.duplicate_count) == self.raw_count

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "raw_count": self.raw_count,
            "unique_count": self.unique_count,
            "duplicate_count": self.duplicate_count,
            "accounting_ok": self.accounting_ok,
            "duplicates": [d.to_dict() for d in self.duplicate_records],
        }


def deduplicate_candidates(
    candidates: Sequence[CandidateRecord | dict[str, Any]],
) -> DeduplicationResult:
    """Deduplicate strictly by normalized_url while retaining raw URLs and duplicate logs.

    Distinct documents sharing identical or similar headlines MUST remain separate
    candidates as long as their normalized URLs differ.
    """
    kept_by_norm: dict[str, CandidateRecord] = {}
    unique_list: list[CandidateRecord] = []
    duplicate_records: list[DuplicateRecord] = []
    raw_count = 0

    for item in candidates:
        rec = CandidateRecord.from_dict(item)
        if not rec.url:
            continue
        raw_count += 1
        norm_key = rec.normalized_url or normalize_url_for_comparison(rec.url)
        rec.normalized_url = norm_key
        if not norm_key:
            unique_list.append(rec)
            continue

        if norm_key in kept_by_norm:
            kept = kept_by_norm[norm_key]
            dup = DuplicateRecord(
                duplicate_candidate_id=rec.candidate_id,
                duplicate_url=rec.url,
                kept_candidate_id=kept.candidate_id,
                kept_url=kept.url,
                normalized_url=norm_key,
                discovery_category=rec.discovery_category,
                title=rec.title,
                domain=rec.domain,
                language=rec.language,
                source_country=rec.source_country,
                gdelt_seen_date=rec.gdelt_seen_date,
            )
            duplicate_records.append(dup)
            logging.info(
                "Mükerrer URL kaydedildi (normalized_url eşleşmesi): kept=%s (%s) <- duplicate=%s (%s)",
                kept.url,
                kept.discovery_category or "-",
                rec.url,
                rec.discovery_category or "-",
            )
            continue

        kept_by_norm[norm_key] = rec
        unique_list.append(rec)

    return DeduplicationResult(
        unique_candidates=unique_list,
        duplicate_records=duplicate_records,
        raw_count=raw_count,
        unique_count=len(unique_list),
        duplicate_count=len(duplicate_records),
    )
