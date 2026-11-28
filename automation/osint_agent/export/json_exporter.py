"""Atomic, rerun-safe JSON export utilities for OSINT pipelines."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from ..config import allocate_output_path


def write_json_atomic(
    target_path: Path,
    payload: dict[str, Any],
    *,
    allow_overwrite: bool = True,
) -> Path:
    """Atomically write JSON to target_path using a sibling temp file, fsync, and os.replace."""
    if not allow_overwrite and target_path.exists():
        raise FileExistsError(f"Refusing to overwrite existing output file: {target_path}")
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
        if not allow_overwrite and target_path.exists():
            raise FileExistsError(f"Refusing to overwrite existing output file: {target_path}")
        os.replace(tmp_path, target_path)
        tmp_path = None
        return target_path
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def allocate_batch_dir(inbox_dir: Path, prefix: str, run_date: str, tz: ZoneInfo) -> Path:
    """Allocate a non-overwriting per-run raw batch artifact directory."""
    stamp = datetime.now(tz).strftime("%H-%M-%S")
    base = inbox_dir / f"batches_{prefix}_{run_date}_{stamp}"
    counter = 1
    while base.exists():
        base = inbox_dir / f"batches_{prefix}_{run_date}_{stamp}_{counter}"
        counter += 1
    base.mkdir(parents=True, exist_ok=True)
    return base


def export_raw_batch_json(batch_dir: Path, batch_index: int, payload: dict[str, Any]) -> Path:
    """Persist raw per-batch response metadata and text atomically before validation."""
    dest = batch_dir / f"batch_{batch_index:02d}_raw.json"
    return write_json_atomic(dest, payload)


def export_structured_json(
    inbox_dir: Path,
    prefix: str,
    run_date: str,
    consolidated: dict[str, Any],
    tz: ZoneInfo,
) -> Path:
    """Write consolidated structured JSON to a rerun-safe atomic path."""
    dest = allocate_output_path(inbox_dir, prefix, run_date, "json", tz=tz)
    return write_json_atomic(dest, consolidated, allow_overwrite=False)


def export_audit_json(
    inbox_dir: Path,
    prefix: str,
    run_date: str,
    audit: dict[str, Any],
    tz: ZoneInfo,
) -> Path:
    """Write consolidated audit JSON to a rerun-safe atomic path."""
    dest = allocate_output_path(inbox_dir, prefix, run_date, "json", tz=tz)
    return write_json_atomic(dest, audit, allow_overwrite=False)


def export_dry_run_json(
    inbox_dir: Path,
    prefix: str,
    run_date: str,
    plan: dict[str, Any],
    tz: ZoneInfo,
) -> Path:
    """Write dry-run cost/batch plan JSON to a rerun-safe atomic path."""
    dest = allocate_output_path(inbox_dir, prefix, run_date, "json", tz=tz)
    return write_json_atomic(dest, plan, allow_overwrite=False)
