"""Shared offline test helpers and hard network guard for Phase 0+ regression tests."""

from __future__ import annotations

import logging
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
AUTOMATION_DIR = TESTS_DIR.parent
ROOT = AUTOMATION_DIR.parent

if str(AUTOMATION_DIR) not in sys.path:
    sys.path.insert(0, str(AUTOMATION_DIR))

GDELT_2026_11_22 = ROOT / "02_Raw_Data" / "Gemini_Inbox" / "gdelt_candidates_2026-11-22.json"
MISTRAL_SAMPLE_CANDS = ROOT / "02_Raw_Data" / "Mistral_Inbox" / "mistral_sample_candidates_2026-11-22.json"
MISTRAL_SAMPLE_STRUCTURED = (
    ROOT / "02_Raw_Data" / "Mistral_Inbox" / "mistral_small_latest_sample_structured_2026-11-22.json"
)
CSV_2026_11_22 = ROOT / "01_Sources" / "weekly_sources_2026-11-22.csv"
RULES_MD = ROOT / "00_Rules" / "rules.md"
DISCOVERY_PROMPT_MD = ROOT / "00_Rules" / "free_tier_source_discovery_prompt.md"


def _blocked_network(*_args, **_kwargs):
    raise RuntimeError("OFFLINE_GUARD: Live network access is blocked during offline regression tests.")


def _clear_root_loggers() -> None:
    logging.shutdown()
    root_logger = logging.getLogger()
    for handler in list(root_logger.handlers):
        try:
            handler.close()
        except Exception:
            pass
        root_logger.removeHandler(handler)


class OfflineTestCase(unittest.TestCase):
    """Base TestCase that blocks real sockets and isolates outputs to a temp directory."""

    def setUp(self) -> None:
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory(prefix="osint_test_")
        self.tmp_dir = Path(self._tmp.name)
        self._sock_patch = mock.patch.object(socket, "socket", side_effect=_blocked_network)
        self._conn_patch = mock.patch.object(socket, "create_connection", side_effect=_blocked_network)
        self._sock_patch.start()
        self._conn_patch.start()

    def tearDown(self) -> None:
        _clear_root_loggers()
        self._conn_patch.stop()
        self._sock_patch.stop()
        self._tmp.cleanup()
        super().tearDown()
