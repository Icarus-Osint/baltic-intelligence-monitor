"""LLM-independent GDELT collection, page enrichment, and atomic checkpointing."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from ..config import ProjectSettings, allocate_output_path, compute_date_window, load_settings
from ..config_loader import load_queries_config
from ..gdelt_collector import (
    GdeltCollectionResult,
    GdeltQueryResult,
    collect_gdelt_categories,
    inspect_page_metadata,
)
from ..models import CandidateRecord, mark_not_inspected_beyond_limit


@dataclass
class CollectionStageOutcome:
    collection: GdeltCollectionResult
    candidates: list[dict[str, Any]]
    checkpoint_path: Path | None
    payload: dict[str, Any]
    start_date: str
    end_date: str
    run_date: str


def write_json_atomic(target_path: Path, payload: dict[str, Any]) -> Path:
    """Atomically write JSON to target_path using a sibling temp file, fsync, and os.replace."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target_path.parent,
            prefix=f".{target_path.stem}_",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target_path)
        tmp_path = None
        return target_path
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def enrich_candidates(
    candidates: Sequence[dict[str, Any] | CandidateRecord],
    *,
    settings: ProjectSettings | None = None,
    max_pages: int | None = None,
    inspect_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> list[dict[str, Any]]:
    """Inspect up to max_pages candidates and normalize ALL records uniformly."""
    cfg = settings or load_settings()
    limit = cfg.max_pages_to_inspect if max_pages is None else max(0, int(max_pages))
    fn = inspect_fn or (lambda item: inspect_page_metadata(item, settings=cfg))

    enriched: list[dict[str, Any]] = []
    inspect_total = min(limit, len(candidates))
    for index, raw_cand in enumerate(candidates[:limit], start=1):
        base_dict = CandidateRecord.from_dict(raw_cand).to_dict()
        inspected = fn(base_dict)
        enriched.append(CandidateRecord.from_dict(inspected).to_dict())
        if index % 10 == 0:
            logging.info("Sayfa kontrolü: %d/%d", index, inspect_total)
        if index < inspect_total:
            sleep_fn(0.2)

    for raw_cand in candidates[limit:]:
        enriched.append(mark_not_inspected_beyond_limit(raw_cand).to_dict())

    return enriched


def build_checkpoint_payload(
    *,
    candidates: Sequence[dict[str, Any] | CandidateRecord],
    collection: GdeltCollectionResult,
    run_date: str,
    start_date: str,
    end_date: str,
    settings: ProjectSettings,
    sample_mode: bool = False,
) -> dict[str, Any]:
    normalized_candidates = [CandidateRecord.from_dict(c).to_dict() for c in candidates]
    return {
        "schema_version": "2.0",
        "collected_at": datetime.now(settings.tz).isoformat(),
        "run_date": run_date,
        "research_window": {"start": start_date, "end": end_date, "inclusive": True},
        "discovery_source": "GDELT DOC 2.0 API",
        "note": (
            "GDELT is a discovery index, not a comprehensive or authoritative source register. "
            "Page checks are automated and do not prove factual accuracy."
        ),
        "sample_mode": sample_mode,
        "total_pool_count": len(normalized_candidates),
        "collector_diagnostics": collection.to_diagnostics_payload(),
        "coverage_gaps": collection.coverage_gaps,
        "zero_result_categories": collection.zero_result_categories,
        "duplicate_candidates": collection.duplicate_candidates,
        "candidates": normalized_candidates,
    }


def run_collection_stage(
    *,
    settings: ProjectSettings | None = None,
    output_dir: Path | None = None,
    output_prefix: str = "gdelt_candidates",
    searches: Sequence[tuple[str, str]] | None = None,
    inspect_pages: bool = True,
    max_pages: int | None = None,
    write_checkpoint: bool = True,
    query_fn: Callable[..., GdeltQueryResult | list[dict[str, Any]]] | None = None,
    inspect_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> CollectionStageOutcome:
    """Validate queries config, collect GDELT candidates, enrich pages, and atomically checkpoint."""
    cfg = settings or load_settings()
    active_searches = tuple(searches) if searches is not None else load_queries_config(cfg.config_dir)

    start_utc, end_utc, start_date, end_date = compute_date_window(cfg.tz)
    run_date = end_date

    collection = collect_gdelt_categories(
        active_searches,
        start_utc,
        end_utc,
        settings=cfg,
        sleep_fn=sleep_fn,
        query_fn=query_fn,
    )
    for diag in collection.diagnostics:
        logging.info("%s sorgusu: %d aday (%s)", diag.category, diag.returned_count, diag.status)

    if not collection.candidates:
        empty_payload = build_checkpoint_payload(
            candidates=[],
            collection=collection,
            run_date=run_date,
            start_date=start_date,
            end_date=end_date,
            settings=cfg,
        )
        return CollectionStageOutcome(
            collection=collection,
            candidates=[],
            checkpoint_path=None,
            payload=empty_payload,
            start_date=start_date,
            end_date=end_date,
            run_date=run_date,
        )

    effective_limit = 0 if not inspect_pages else max_pages
    enriched = enrich_candidates(
        collection.candidates,
        settings=cfg,
        max_pages=effective_limit,
        inspect_fn=inspect_fn,
        sleep_fn=sleep_fn,
    )
    payload = build_checkpoint_payload(
        candidates=enriched,
        collection=collection,
        run_date=run_date,
        start_date=start_date,
        end_date=end_date,
        settings=cfg,
    )

    checkpoint_path: Path | None = None
    if write_checkpoint:
        target_dir = output_dir or cfg.gemini_inbox_dir
        dest = allocate_output_path(target_dir, output_prefix, run_date, "json", tz=cfg.tz)
        checkpoint_path = write_json_atomic(dest, payload)
        logging.info("Ham aday envanteri kaydedildi: %s", checkpoint_path)

    return CollectionStageOutcome(
        collection=collection,
        candidates=enriched,
        checkpoint_path=checkpoint_path,
        payload=payload,
        start_date=start_date,
        end_date=end_date,
        run_date=run_date,
    )


def load_checkpoint_candidates(json_path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Load an existing raw or enriched candidate JSON file into uniform CandidateRecord dicts."""
    raw_payload = json.loads(json_path.read_text(encoding="utf-8"))
    if not isinstance(raw_payload, dict) or not isinstance(raw_payload.get("candidates"), list):
        raise ValueError(f"Invalid candidate JSON schema in {json_path}")
    normalized = [CandidateRecord.from_dict(item).to_dict() for item in raw_payload["candidates"]]
    return raw_payload, normalized
