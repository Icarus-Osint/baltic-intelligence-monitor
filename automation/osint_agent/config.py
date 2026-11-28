"""Centralized configuration loading, date-window calculation, and rerun-safe paths."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time as dt_time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

DEFAULT_GDELT_SEARCHES: tuple[tuple[str, str], ...] = (
    (
        "Estonia",
        "(Estonia OR Eesti OR Estonian) (language OR education OR citizenship OR media OR minority OR parliament OR security OR defence OR defense OR election OR Russian)",
    ),
    (
        "Latvia",
        "(Latvia OR Latvian OR Latvija) (language OR education OR citizenship OR media OR minority OR parliament OR security OR defence OR defense OR election OR Russian)",
    ),
    (
        "Lithuania",
        "(Lithuania OR Lithuanian OR Lietuva) (parliament OR government OR defence OR defense OR security OR energy OR sanctions OR NATO OR Russia)",
    ),
    (
        "Russia",
        "(Russia OR Russian) (Estonia OR Latvia OR Lithuania OR Baltic) (policy OR security OR NATO OR language OR minority OR disinformation OR sanctions)",
    ),
    (
        "Ukraine",
        "(Ukraine OR Ukrainian) (Estonia OR Latvia OR Lithuania OR Baltic OR NATO) (war OR security OR defence OR defense OR assistance OR sanctions OR energy)",
    ),
    (
        "Regional actors",
        '("Baltic states" OR "Baltic region") (NATO OR EU OR Belarus OR Poland OR Nordic OR Sweden OR Finland OR infrastructure OR security)',
    ),
    (
        "De-Russification",
        '(derussification OR "de-Russification" OR "Russian language" OR Russification) (Estonia OR Latvia OR Lithuania)',
    ),
)

_PLACEHOLDER_PREFIX = "PASTE_YOUR_"


def _read_float_env(name: str, default: float, minimum: float = 0.0) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        val = float(raw)
    except ValueError:
        return default
    return max(minimum, val)


def _read_int_env(name: str, default: int, minimum: int = 0) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        val = int(raw)
    except ValueError:
        return default
    return max(minimum, val)


@dataclass(frozen=True)
class ProjectSettings:
    root_dir: Path
    automation_dir: Path
    config_dir: Path
    env_file: Path
    prompt_file: Path
    log_dir: Path
    gemini_inbox_dir: Path
    mistral_inbox_dir: Path
    tz: ZoneInfo
    user_agent: str
    # Independent GDELT collector configuration
    # 5.5s is a conservative configurable spacing assumption, not an official SLA guarantee.
    gdelt_url: str
    gdelt_max_per_query: int
    gdelt_request_interval_sec: float
    gdelt_timeout_sec: float
    gdelt_max_retries: int
    gdelt_backoff_base_sec: float
    gdelt_backoff_max_sec: float
    gdelt_max_retry_after_sec: float
    gdelt_max_response_bytes: int
    # Independent page metadata inspection configuration
    max_unique_candidates: int
    max_pages_to_inspect: int
    page_timeout_sec: float
    page_max_response_bytes: int
    page_text_limit: int
    # Independent Gemini provider configuration (zero retries)
    gemini_model_default: str
    gemini_timeout_ms: int
    gemini_max_retries: int
    # Independent Mistral provider configuration (zero retries)
    mistral_endpoint: str
    mistral_model_default: str
    mistral_timeout_sec: float
    mistral_max_retries: int
    mistral_batch_size_default: int
    mistral_max_tokens_default: int
    mistral_max_total_cost_default: float


def load_settings(automation_dir: Path | None = None) -> ProjectSettings:
    """Resolve paths and independent provider defaults without reading live credentials."""
    auto_dir = (automation_dir or Path(__file__).resolve().parents[1]).resolve()
    root_dir = auto_dir.parent
    tz_name = os.getenv("OSINT_TIMEZONE", "Europe/Istanbul").strip() or "Europe/Istanbul"
    prompt_override = os.getenv("OSINT_PROMPT_FILE", "").strip()
    prompt_file = Path(prompt_override) if prompt_override else (root_dir / "00_Rules" / "free_tier_source_discovery_prompt.md")
    config_override = os.getenv("OSINT_CONFIG_DIR", "").strip()
    config_dir = Path(config_override) if config_override else (auto_dir / "config")

    return ProjectSettings(
        root_dir=root_dir,
        automation_dir=auto_dir,
        config_dir=config_dir,
        env_file=auto_dir / ".env",
        prompt_file=prompt_file,
        log_dir=auto_dir / "logs",
        gemini_inbox_dir=root_dir / "02_Raw_Data" / "Gemini_Inbox",
        mistral_inbox_dir=root_dir / "02_Raw_Data" / "Mistral_Inbox",
        tz=ZoneInfo(tz_name),
        user_agent="Mozilla/5.0 (compatible; OSINTResearchStudent/1.0)",
        gdelt_url="https://api.gdeltproject.org/api/v2/doc/doc",
        gdelt_max_per_query=35,
        gdelt_request_interval_sec=_read_float_env("GDELT_REQUEST_INTERVAL_SEC", 5.5, minimum=0.0),
        gdelt_timeout_sec=_read_float_env("GDELT_TIMEOUT_SEC", 35.0, minimum=1.0),
        gdelt_max_retries=_read_int_env("GDELT_MAX_RETRIES", 2, minimum=0),
        gdelt_backoff_base_sec=_read_float_env("GDELT_BACKOFF_BASE_SEC", 5.0, minimum=0.0),
        gdelt_backoff_max_sec=_read_float_env("GDELT_BACKOFF_MAX_SEC", 30.0, minimum=0.0),
        gdelt_max_retry_after_sec=_read_float_env("GDELT_MAX_RETRY_AFTER_SEC", 60.0, minimum=0.0),
        gdelt_max_response_bytes=_read_int_env("GDELT_MAX_RESPONSE_BYTES", 5_000_000, minimum=1024),
        max_unique_candidates=90,
        max_pages_to_inspect=60,
        page_timeout_sec=_read_float_env("PAGE_TIMEOUT_SEC", 18.0, minimum=1.0),
        page_max_response_bytes=_read_int_env("PAGE_MAX_RESPONSE_BYTES", 2_000_000, minimum=1024),
        page_text_limit=1800,
        gemini_model_default="gemini-3.1-flash-lite",
        gemini_timeout_ms=_read_int_env("GEMINI_TIMEOUT_MS", 120_000, minimum=1000),
        gemini_max_retries=0,
        mistral_endpoint="https://api.mistral.ai/v1/chat/completions",
        mistral_model_default="mistral-small-latest",
        mistral_timeout_sec=_read_float_env("MISTRAL_TIMEOUT_SEC", 120.0, minimum=1.0),
        mistral_max_retries=0,
        mistral_batch_size_default=6,
        mistral_max_tokens_default=4500,
        mistral_max_total_cost_default=0.10,
    )


def load_env_secret(
    env_var: str,
    env_file: Path | None = None,
    load_dotenv_fn: Callable[..., bool] | None = None,
) -> str:
    """Load a credential from .env or environment, rejecting placeholder values."""
    loader = load_dotenv_fn or load_dotenv
    if env_file is not None and env_file.exists():
        loader(env_file)
    val = os.getenv(env_var, "").strip()
    if not val or val.startswith(_PLACEHOLDER_PREFIX):
        return ""
    return val


def compute_date_window(tz: ZoneInfo | None = None, days: int = 7) -> tuple[datetime, datetime, str, str]:
    """Return inclusive UTC start/end timestamps and ISO local date strings."""
    zone = tz or ZoneInfo("Europe/Istanbul")
    today = datetime.now(zone).date()
    start_day = today - timedelta(days=max(0, days - 1))
    start_local = datetime.combine(start_day, dt_time.min, tzinfo=zone)
    end_local = datetime.combine(today, dt_time.max, tzinfo=zone)
    return (
        start_local.astimezone(timezone.utc),
        end_local.astimezone(timezone.utc),
        start_day.isoformat(),
        today.isoformat(),
    )


def allocate_output_path(
    target_dir: Path,
    prefix: str,
    run_date: str,
    suffix: str,
    tz: ZoneInfo | None = None,
) -> Path:
    """Allocate a collision-safe, non-overwriting output file path inside target_dir."""
    zone = tz or ZoneInfo("Europe/Istanbul")
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / f"{prefix}_{run_date}.{suffix}"
    if not path.exists():
        return path
    stamp = datetime.now(zone).strftime("%H-%M-%S")
    candidate = target_dir / f"{prefix}_{run_date}_rerun_{stamp}.{suffix}"
    counter = 1
    while candidate.exists():
        candidate = target_dir / f"{prefix}_{run_date}_rerun_{stamp}_{counter}.{suffix}"
        counter += 1
    return candidate


def build_mistral_production_profile(
    settings: ProjectSettings,
    default_max_total_cost: float | None = None,
) -> dict[str, object]:
    """Return the single canonical Mistral-only operational production profile."""
    max_cost = float(
        settings.mistral_max_total_cost_default
        if default_max_total_cost is None
        else default_max_total_cost
    )
    model = settings.mistral_model_default
    batch_size = int(settings.mistral_batch_size_default)
    max_tokens = int(settings.mistral_max_tokens_default)
    max_cost_str = f"{max_cost:.2f}"
    base_flags = [
        "--structured",
        "--model",
        model,
        "--batch-size",
        str(batch_size),
        "--max-tokens",
        str(max_tokens),
        "--max-total-cost",
        max_cost_str,
        "--stop-on-critical-provenance",
    ]
    cli_flags = ["--live-gdelt", *base_flags]
    dry_run_flags = ["--dry-run", *base_flags]
    return {
        "provider": "mistral",
        "model": model,
        "structured": True,
        "batch_size": batch_size,
        "max_tokens": max_tokens,
        "max_total_cost": max_cost,
        "stop_on_critical_provenance": True,
        "live_gdelt": True,
        "max_retries": int(settings.mistral_max_retries),
        "provider_fallback": "none",
        "task_name": "OSINT Mistral Weekly Research",
        "legacy_gemini_task_name": "OSINT Gemini Weekly Research",
        "cli_flags": cli_flags,
        "cli_flags_str": " ".join(cli_flags),
        "dry_run_flags": dry_run_flags,
        "dry_run_flags_str": " ".join(dry_run_flags),
    }
