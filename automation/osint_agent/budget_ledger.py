"""Persistent local weekly budget ledger and exclusive paid-execution lock.

Kept strictly outside Git and private research directories (`OSINT_BUDGET_STATE_DIR`
or per-user local application state). Uses conservative write-ahead reservations
before every paid request and clearly distinguishes calculated list-rate usage
from official provider billing invoices.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .config import ProjectSettings
from .export.json_exporter import write_json_atomic
from .providers.base import ProviderResponse

BILLING_DISCLAIMER = (
    "Calculated from published list rates and reported token usage (or conservative "
    "worst-case estimates); heuristic estimates do NOT guarantee official provider billing invoices."
)

ALLOWED_ENTRY_STATUSES = frozenset({
    "submitted_in_flight",
    "completed",
    "completed_uncertain_cost",
    "interrupted_or_uncertain_cost",
    "rejected_by_provider_no_usage",
})

_ACTIVE_DUPLICATE_STATUSES = frozenset({
    "submitted_in_flight",
    "completed",
    "completed_uncertain_cost",
    "interrupted_or_uncertain_cost",
})

_UNCERTAIN_RESERVED_STATUSES = frozenset({
    "submitted_in_flight",
    "interrupted_or_uncertain_cost",
    "completed_uncertain_cost",
})


class BudgetLedgerIntegrityError(ValueError):
    """Raised when the persistent weekly spending ledger is malformed or inconsistent."""


class ExecutionLockError(RuntimeError):
    """Raised when another paid automation execution already holds the exclusive lock."""


def resolve_budget_state_dir(settings: ProjectSettings | None = None) -> Path:
    """Resolve the runtime state directory strictly outside the Git/research workspace."""
    override = os.getenv("OSINT_BUDGET_STATE_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if os.name == "nt":
        base = Path(os.getenv("LOCALAPPDATA") or os.getenv("USERPROFILE") or Path.home())
        return (base / "OSINT-Research" / "runtime_budget").resolve()
    xdg = os.getenv("XDG_STATE_HOME", "").strip()
    base = Path(xdg) if xdg else (Path.home() / ".local" / "state")
    return (base / "osint-research" / "runtime_budget").resolve()


def get_week_period(tz: ZoneInfo, now: datetime | None = None) -> dict[str, str]:
    """Return ISO calendar week identifier and local Monday–Sunday date bounds."""
    current = (now.astimezone(tz) if now is not None else datetime.now(tz)).date()
    iso_year, iso_week, iso_weekday = current.isocalendar()
    week_start = current - timedelta(days=iso_weekday - 1)
    week_end = week_start + timedelta(days=6)
    return {
        "week_key": f"{iso_year}-W{iso_week:02d}",
        "week_start": week_start.isoformat(),
        "week_end": week_end.isoformat(),
    }


def compute_batch_fingerprint(
    *,
    provider: str,
    model: str,
    max_tokens: int,
    structured: bool,
    candidates: Sequence[dict[str, Any]],
) -> str:
    """Compute a deterministic SHA-256 fingerprint for a batch to block duplicate resubmission."""
    payload = {
        "provider": str(provider).strip().lower(),
        "model": str(model).strip(),
        "max_tokens": int(max_tokens),
        "structured": bool(structured),
        "candidates": [
            {
                "candidate_id": str(c.get("candidate_id") or "").strip(),
                "original_url": str(c.get("url") or c.get("original_url") or "").strip(),
                "title": str(c.get("title") or "").strip(),
                "page_title": str(c.get("page_title") or "").strip(),
                "page_text_excerpt": str(c.get("page_text_excerpt") or "").strip(),
            }
            for c in candidates
        ],
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _is_valid_non_negative_number(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and float(val) >= 0.0


class PaidExecutionLock:
    """Exclusive atomic filesystem lock preventing concurrent manual/scheduled paid runs."""

    def __init__(
        self,
        state_dir: Path,
        *,
        provider: str,
        model: str,
        tz: ZoneInfo,
        execution_source: str = "cli",
    ) -> None:
        self.state_dir = Path(state_dir)
        self.lock_path = self.state_dir / "paid_execution.lock"
        self.provider = provider
        self.model = model
        self.tz = tz
        self.execution_source = execution_source
        self.run_id = str(uuid.uuid4())
        self._acquired = False

    def acquire(self) -> PaidExecutionLock:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        try:
            fd = os.open(str(self.lock_path), flags)
        except FileExistsError as exc:
            holder = ""
            try:
                holder = self.lock_path.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                holder = "<unreadable lock metadata>"
            raise ExecutionLockError(
                f"Active paid execution lock already exists at {self.lock_path}: {holder}"
            ) from exc

        try:
            meta = {
                "run_id": self.run_id,
                "pid": os.getpid(),
                "hostname": socket.gethostname(),
                "provider": self.provider,
                "model": self.model,
                "execution_source": self.execution_source,
                "started_at": datetime.now(self.tz).isoformat(),
            }
            os.write(fd, (json.dumps(meta, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        self._acquired = True
        return self

    def release(self) -> None:
        if not self._acquired:
            return
        try:
            if self.lock_path.exists():
                raw = self.lock_path.read_text(encoding="utf-8", errors="replace")
                data = json.loads(raw)
                if isinstance(data, dict) and data.get("run_id") == self.run_id:
                    self.lock_path.unlink(missing_ok=True)
        except Exception:
            # Never raise on lock cleanup if JSON was partially inaccessible; leave manual trace if unknown owner
            pass
        finally:
            self._acquired = False

    def __enter__(self) -> PaidExecutionLock:
        return self.acquire()

    def __exit__(self, *_exc_info: object) -> None:
        self.release()


class WeeklyBudgetLedger:
    """Fail-safe persistent weekly spend ledger using write-ahead worst-case reservations."""

    def __init__(self, state_dir: Path, tz: ZoneInfo) -> None:
        self.state_dir = Path(state_dir)
        self.ledger_path = self.state_dir / "weekly_budget_ledger.json"
        self.tz = tz

    def load_and_validate(self) -> dict[str, Any]:
        if not self.ledger_path.exists():
            return {
                "schema_version": "1.0",
                "billing_disclaimer": BILLING_DISCLAIMER,
                "entries": [],
            }
        try:
            raw = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise BudgetLedgerIntegrityError(
                f"Cannot read/parse weekly budget ledger {self.ledger_path}: {exc}"
            ) from exc

        if not isinstance(raw, dict) or raw.get("schema_version") != "1.0":
            raise BudgetLedgerIntegrityError(
                f"Invalid weekly budget ledger schema_version in {self.ledger_path}"
            )
        entries = raw.get("entries")
        if not isinstance(entries, list):
            raise BudgetLedgerIntegrityError(
                f"Weekly budget ledger 'entries' must be a list in {self.ledger_path}"
            )

        required = ("entry_id", "week_key", "provider", "status", "batch_fingerprint")
        for idx, entry in enumerate(entries):
            if not isinstance(entry, dict):
                raise BudgetLedgerIntegrityError(f"Ledger entry #{idx} is not an object")
            for field_name in required:
                val = entry.get(field_name)
                if not isinstance(val, str) or not val.strip():
                    raise BudgetLedgerIntegrityError(f"Ledger entry #{idx} missing '{field_name}'")
            status = entry["status"]
            if status not in ALLOWED_ENTRY_STATUSES:
                raise BudgetLedgerIntegrityError(f"Ledger entry #{idx} has unknown status '{status}'")
            calc_cost = entry.get("calculated_usage_cost_usd")
            if calc_cost is not None and not _is_valid_non_negative_number(calc_cost):
                raise BudgetLedgerIntegrityError(f"Ledger entry #{idx} has invalid calculated_usage_cost_usd")
            res_cost = entry.get("reserved_worst_case_cost_usd")
            if res_cost is not None and not _is_valid_non_negative_number(res_cost):
                raise BudgetLedgerIntegrityError(f"Ledger entry #{idx} has invalid reserved_worst_case_cost_usd")
            if status == "completed" and calc_cost is None:
                raise BudgetLedgerIntegrityError(
                    f"Ledger entry #{idx} is marked 'completed' without calculated_usage_cost_usd"
                )
        return raw

    def summarize_week(
        self,
        *,
        provider: str,
        week_key: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        period = get_week_period(self.tz, now=now)
        eff_week = week_key or period["week_key"]
        eff_provider = provider.strip().lower()
        data = self.load_and_validate()

        calculated_spent = 0.0
        uncertain_reserved = 0.0
        unbounded_spend = False
        entry_count = 0
        in_flight_count = 0
        uncertain_count = 0
        provider_rejected_count = 0
        submitted_fingerprints: set[str] = set()

        for entry in data["entries"]:
            if entry.get("week_key") != eff_week or str(entry.get("provider") or "").strip().lower() != eff_provider:
                continue
            entry_count += 1
            status = entry["status"]
            if status in _ACTIVE_DUPLICATE_STATUSES:
                submitted_fingerprints.add(entry["batch_fingerprint"])

            if status == "completed":
                calculated_spent = round(calculated_spent + float(entry["calculated_usage_cost_usd"]), 8)
            elif status in _UNCERTAIN_RESERVED_STATUSES:
                if status == "submitted_in_flight":
                    in_flight_count += 1
                else:
                    uncertain_count += 1
                res_cost = entry.get("reserved_worst_case_cost_usd")
                if res_cost is None:
                    unbounded_spend = True
                else:
                    uncertain_reserved = round(uncertain_reserved + float(res_cost), 8)
            elif status == "rejected_by_provider_no_usage":
                provider_rejected_count += 1

        conservative_committed = round(calculated_spent + uncertain_reserved, 8)
        return {
            "ledger_path": str(self.ledger_path),
            "week_key": eff_week,
            "week_start": period["week_start"],
            "week_end": period["week_end"],
            "provider": eff_provider,
            "calculated_spent_usd": calculated_spent,
            "uncertain_reserved_usd": uncertain_reserved,
            "conservative_committed_usd": conservative_committed,
            "unbounded_spend": unbounded_spend,
            "entry_count": entry_count,
            "in_flight_count": in_flight_count,
            "uncertain_count": uncertain_count,
            "provider_rejected_count": provider_rejected_count,
            "submitted_fingerprints": sorted(submitted_fingerprints),
            "billing_disclaimer": BILLING_DISCLAIMER,
        }

    def check_and_reserve_batch(
        self,
        *,
        provider: str,
        model: str,
        max_tokens: int,
        structured: bool,
        candidates: Sequence[dict[str, Any]],
        batch_index: int,
        batch_worst_cost: float | None,
        weekly_cap_usd: float,
        allow_unknown_pricing: bool,
        run_id: str,
        now: datetime | None = None,
    ) -> tuple[str | None, str]:
        """Validate weekly cap + duplicate guard and atomically persist in-flight reservation."""
        period = get_week_period(self.tz, now=now)
        week_key = period["week_key"]
        fp = compute_batch_fingerprint(
            provider=provider,
            model=model,
            max_tokens=max_tokens,
            structured=structured,
            candidates=candidates,
        )
        try:
            summary = self.summarize_week(provider=provider, week_key=week_key, now=now)
            data = self.load_and_validate()
        except BudgetLedgerIntegrityError as exc:
            return None, f"weekly_budget_ledger_corrupt:{exc}"

        if summary["unbounded_spend"]:
            return None, f"weekly_budget_unbounded_prior_spend(week={week_key})"

        if fp in summary["submitted_fingerprints"]:
            return None, f"duplicate_batch_resubmission_blocked_batch_{batch_index}(fingerprint={fp[:12]})"

        if batch_worst_cost is None and not allow_unknown_pricing:
            return None, f"unknown_model_pricing_blocked_before_batch_{batch_index}(model={model})"

        prior = float(summary["conservative_committed_usd"])
        if batch_worst_cost is not None and round(prior + float(batch_worst_cost), 8) > round(float(weekly_cap_usd), 8):
            return (
                None,
                f"weekly_budget_exceeded_before_batch_{batch_index}"
                f"(week={week_key},prior={prior:.6f},worst={batch_worst_cost:.6f},cap={weekly_cap_usd:.4f})",
            )

        entry_id = f"{week_key}_{provider.strip().lower()}_{run_id[:8]}_b{batch_index}_{uuid.uuid4().hex[:8]}"
        basis = (
            "reserved_in_flight_worst_case"
            if batch_worst_cost is not None
            else "unknown_pricing_approved_unbounded"
        )
        new_entry = {
            "entry_id": entry_id,
            "run_id": run_id,
            "week_key": week_key,
            "week_start": period["week_start"],
            "week_end": period["week_end"],
            "provider": provider.strip().lower(),
            "requested_model": model,
            "actual_model": None,
            "batch_index": batch_index,
            "structured": bool(structured),
            "max_tokens": int(max_tokens),
            "candidate_ids": [str(c.get("candidate_id") or "").strip() for c in candidates],
            "batch_fingerprint": fp,
            "status": "submitted_in_flight",
            "reserved_worst_case_cost_usd": float(batch_worst_cost) if batch_worst_cost is not None else None,
            "calculated_usage_cost_usd": None,
            "cost_accounting_basis": basis,
            "http_status": None,
            "prompt_tokens": None,
            "completion_tokens": None,
            "total_tokens": None,
            "error_type": "",
            "submitted_at": (now.astimezone(self.tz) if now is not None else datetime.now(self.tz)).isoformat(),
            "completed_at": None,
        }
        data["schema_version"] = "1.0"
        data["billing_disclaimer"] = BILLING_DISCLAIMER
        data["entries"].append(new_entry)
        write_json_atomic(self.ledger_path, data)
        return entry_id, ""

    def finalize_batch_entry(
        self,
        entry_id: str,
        *,
        resp: ProviderResponse | None,
        unexpected_error: str = "",
        now: datetime | None = None,
    ) -> None:
        """Update an existing reserved ledger entry after provider call (never deletes history)."""
        data = self.load_and_validate()
        target: dict[str, Any] | None = None
        for entry in data["entries"]:
            if entry.get("entry_id") == entry_id:
                target = entry
                break
        if target is None:
            raise BudgetLedgerIntegrityError(f"Cannot finalize missing ledger entry_id '{entry_id}'")

        ts = (now.astimezone(self.tz) if now is not None else datetime.now(self.tz)).isoformat()
        target["completed_at"] = ts

        if resp is None:
            target["status"] = "interrupted_or_uncertain_cost"
            target["calculated_usage_cost_usd"] = None
            target["cost_accounting_basis"] = "conservative_worst_case_uncertain"
            target["error_type"] = unexpected_error or "unexpected_exception"
        elif resp.ok and resp.token_usage_available and resp.estimated_cost_usd is not None:
            target["status"] = "completed"
            target["actual_model"] = resp.actual_model or target.get("requested_model")
            target["http_status"] = resp.http_status
            target["prompt_tokens"] = resp.prompt_tokens
            target["completion_tokens"] = resp.completion_tokens
            target["total_tokens"] = resp.total_tokens
            target["calculated_usage_cost_usd"] = float(resp.estimated_cost_usd)
            target["cost_accounting_basis"] = "calculated_usage_list_rate"
            target["error_type"] = ""
        elif resp.ok:
            target["status"] = "completed_uncertain_cost"
            target["actual_model"] = resp.actual_model or target.get("requested_model")
            target["http_status"] = resp.http_status
            target["prompt_tokens"] = resp.prompt_tokens
            target["completion_tokens"] = resp.completion_tokens
            target["total_tokens"] = resp.total_tokens
            target["calculated_usage_cost_usd"] = None
            target["cost_accounting_basis"] = "conservative_worst_case_uncertain"
            target["error_type"] = ""
        elif resp.http_status in (401, 403, 429):
            target["status"] = "rejected_by_provider_no_usage"
            target["http_status"] = resp.http_status
            target["calculated_usage_cost_usd"] = 0.0
            target["cost_accounting_basis"] = "provider_rejected_zero_usage"
            target["error_type"] = resp.error_type or f"http_{resp.http_status}"
        else:
            target["status"] = "interrupted_or_uncertain_cost"
            target["http_status"] = resp.http_status
            target["calculated_usage_cost_usd"] = None
            target["cost_accounting_basis"] = "conservative_worst_case_uncertain"
            target["error_type"] = resp.error_type or "interrupted_request"

        write_json_atomic(self.ledger_path, data)
