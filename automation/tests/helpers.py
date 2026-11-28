"""Shared offline test helpers, sanitized fixture resolution, and hard network guard."""

from __future__ import annotations

import contextlib
import logging
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
FIXTURES_DIR = TESTS_DIR / "fixtures"
AUTOMATION_DIR = TESTS_DIR.parent
ROOT = AUTOMATION_DIR.parent

if str(AUTOMATION_DIR) not in sys.path:
    sys.path.insert(0, str(AUTOMATION_DIR))


def _resolve_baseline_path(rel_path: str, fixture_name: str) -> Path:
    override_root = os.getenv("OSINT_BASELINE_DATA_ROOT", "").strip()
    if override_root:
        candidate = Path(override_root) / rel_path
        if candidate.exists():
            return candidate
    local_candidate = ROOT / rel_path
    if local_candidate.exists():
        return local_candidate
    return FIXTURES_DIR / fixture_name


GDELT_2026_11_22 = _resolve_baseline_path(
    "02_Raw_Data/Gemini_Inbox/gdelt_candidates_2026-11-22.json",
    "sanitized_gdelt_77.json",
)
MISTRAL_SAMPLE_CANDS = _resolve_baseline_path(
    "02_Raw_Data/Mistral_Inbox/mistral_sample_candidates_2026-11-22.json",
    "sanitized_sample_8.json",
)
MISTRAL_SAMPLE_STRUCTURED = _resolve_baseline_path(
    "02_Raw_Data/Mistral_Inbox/mistral_small_latest_sample_structured_2026-11-22.json",
    "sanitized_sample_structured.json",
)
CSV_2026_11_22 = _resolve_baseline_path(
    "01_Sources/weekly_sources_2026-11-22.csv",
    "sanitized_weekly_sources.csv",
)
DISCOVERY_PROMPT_MD = _resolve_baseline_path(
    "00_Rules/free_tier_source_discovery_prompt.md",
    "sanitized_prompt.md",
)


def _blocked_network(*_args, **_kwargs):
    raise RuntimeError("OFFLINE_GUARD: Live network access is blocked during offline regression tests.")


def build_stub_genai_types() -> SimpleNamespace:
    """Provide minimal google.genai.types stubs for core-only environments."""
    return SimpleNamespace(
        HttpRetryOptions=lambda **kw: SimpleNamespace(**kw),
        HttpOptions=lambda **kw: SimpleNamespace(**kw),
        GenerateContentConfig=lambda **kw: SimpleNamespace(**kw),
    )


def build_stub_genai_module() -> SimpleNamespace:
    """Provide a minimal google.genai module stub when optional Gemini SDK is absent."""
    return SimpleNamespace(
        Client=mock.MagicMock(),
        types=build_stub_genai_types(),
    )


@contextlib.contextmanager
def ensure_genai_types_importable():
    """Temporarily provide stub google.genai.types when optional Gemini SDK is not installed."""
    try:
        import google.genai.types  # noqa: F401
    except ImportError:
        stub_genai = build_stub_genai_module()
        stub_google = SimpleNamespace(genai=stub_genai)
        with mock.patch.dict(
            sys.modules,
            {
                "google": stub_google,
                "google.genai": stub_genai,
                "google.genai.types": stub_genai.types,
            },
        ):
            yield
        return
    yield


def _clear_root_loggers() -> None:
    logging.shutdown()
    root_logger = logging.getLogger()
    for handler in list(root_logger.handlers):
        try:
            handler.close()
        except Exception:
            pass
        root_logger.removeHandler(handler)
    for flt in list(root_logger.filters):
        root_logger.removeFilter(flt)


class OfflineTestCase(unittest.TestCase):
    """Base TestCase that blocks real sockets and isolates outputs to a temp directory."""

    def setUp(self) -> None:
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory(prefix="osint_test_")
        self.tmp_dir = Path(self._tmp.name)
        self._prev_budget_dir = os.environ.get("OSINT_BUDGET_STATE_DIR")
        os.environ["OSINT_BUDGET_STATE_DIR"] = str(self.tmp_dir / "budget_state")
        self._sock_patch = mock.patch.object(socket, "socket", side_effect=_blocked_network)
        self._conn_patch = mock.patch.object(socket, "create_connection", side_effect=_blocked_network)
        self._sock_patch.start()
        self._conn_patch.start()
        rg_mod = sys.modules.get("run_gemini_research")
        self._rg_genai_patch = None
        if rg_mod is not None and getattr(rg_mod, "genai", None) is None:
            self._rg_genai_patch = mock.patch.object(rg_mod, "genai", build_stub_genai_module())
            self._rg_genai_patch.start()

    def tearDown(self) -> None:
        _clear_root_loggers()
        if getattr(self, "_rg_genai_patch", None) is not None:
            self._rg_genai_patch.stop()
        self._conn_patch.stop()
        self._sock_patch.stop()
        if self._prev_budget_dir is None:
            os.environ.pop("OSINT_BUDGET_STATE_DIR", None)
        else:
            os.environ["OSINT_BUDGET_STATE_DIR"] = self._prev_budget_dir
        self._tmp.cleanup()
        super().tearDown()
