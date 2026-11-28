"""Tests for external JSON config files, strict validation, and explicit sample_mode detection."""

from __future__ import annotations

import json
import os
import sys
import unittest
from unittest import mock

import run_gemini_research as rg
import run_mistral_research as rm
from osint_agent.config_loader import (
    ConfigValidationError,
    load_guardrails_config,
    load_pricing_config,
    load_queries_config,
    validate_all_configs,
)
from tests.helpers import AUTOMATION_DIR, DISCOVERY_PROMPT_MD, GDELT_2026_11_22, OfflineTestCase


class ExternalConfigTests(OfflineTestCase):
    def _copy_valid_configs(self, dest_dir):
        dest_dir.mkdir(parents=True, exist_ok=True)
        for name in ("queries.json", "guardrails.json", "pricing.json"):
            src = AUTOMATION_DIR / "config" / name
            (dest_dir / name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")

    def test_default_external_configs_match_baseline_rules_and_pricing(self) -> None:
        queries, guardrails, pricing = validate_all_configs(AUTOMATION_DIR / "config")
        self.assertEqual(len(queries), 7)
        self.assertEqual([c for c, _ in queries], ["Estonia", "Latvia", "Lithuania", "Russia", "Ukraine", "Regional actors", "De-Russification"])
        self.assertEqual(pricing.default_max_total_cost_usd, 0.10)
        self.assertEqual(pricing.model_pricing_per_m["mistral-small-latest"], (0.15, 0.60))
        self.assertEqual(pricing.model_pricing_per_m["ministral-3b-latest"], (0.10, 0.10))
        self.assertNotIn("Verified", guardrails.allowed_page_access_statuses)

    def test_malformed_or_missing_configs_raise_without_silent_fallback(self) -> None:
        cfg_dir = self.tmp_dir / "bad_cfg"
        cfg_dir.mkdir()

        # 1) Missing config files
        with self.assertRaises(ConfigValidationError):
            load_queries_config(cfg_dir)

        # 2) Malformed JSON
        self._copy_valid_configs(cfg_dir)
        (cfg_dir / "queries.json").write_text("{broken json", encoding="utf-8")
        with self.assertRaises(ConfigValidationError):
            load_queries_config(cfg_dir)

        # 3) Invalid regex pattern in guardrails
        self._copy_valid_configs(cfg_dir)
        g_raw = json.loads((cfg_dir / "guardrails.json").read_text(encoding="utf-8"))
        g_raw["patterns"]["official_institution_domain_re"] = "[unclosed("
        (cfg_dir / "guardrails.json").write_text(json.dumps(g_raw), encoding="utf-8")
        with self.assertRaises(ConfigValidationError):
            load_guardrails_config(cfg_dir)

        # 4) Negative rate in pricing
        self._copy_valid_configs(cfg_dir)
        p_raw = json.loads((cfg_dir / "pricing.json").read_text(encoding="utf-8"))
        p_raw["model_pricing_per_m"]["mistral-small-latest"] = [-0.1, 0.6]
        (cfg_dir / "pricing.json").write_text(json.dumps(p_raw), encoding="utf-8")
        with self.assertRaises(ConfigValidationError):
            load_pricing_config(cfg_dir)

        # 5) Embedded API key/secret forbidden in config JSON
        self._copy_valid_configs(cfg_dir)
        p_raw = json.loads((cfg_dir / "pricing.json").read_text(encoding="utf-8"))
        p_raw["mistral_api_key"] = "should_never_be_here"
        (cfg_dir / "pricing.json").write_text(json.dumps(p_raw), encoding="utf-8")
        with self.assertRaises(ConfigValidationError):
            load_pricing_config(cfg_dir)

    def test_entrypoints_reject_invalid_config_before_network_requests(self) -> None:
        bad_cfg = self.tmp_dir / "bad_runtime_cfg"
        self._copy_valid_configs(bad_cfg)
        (bad_cfg / "queries.json").write_text('{"gdelt_searches": []}', encoding="utf-8")

        with mock.patch.object(rg, "CONFIG_DIR", bad_cfg), \
             mock.patch.object(rg, "LOG_DIR", self.tmp_dir / "g_logs"), \
             mock.patch.object(rg, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch("requests.Session.request", side_effect=AssertionError("Network must not run on bad config")):
            self.assertEqual(rg.main([]), 2)

        with mock.patch.object(rm, "CONFIG_DIR", bad_cfg), \
             mock.patch.object(rm, "LOG_DIR", self.tmp_dir / "m_logs"), \
             mock.patch.object(rm, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch("requests.Session.request", side_effect=AssertionError("Network must not run on bad config")), \
             mock.patch.object(sys, "argv", ["run_mistral_research.py", "--input-json", str(GDELT_2026_11_22), "--structured", "--dry-run"]):
            self.assertEqual(rm.main(), 2)

    def test_explicit_sample_mode_metadata_overrides_parent_dir_name(self) -> None:
        # Put a full non-sample file inside a directory whose path contains "sample_parent"
        parent = self.tmp_dir / "sample_parent_dir"
        parent.mkdir()
        full_file = parent / "full_inventory.json"
        raw = json.loads(GDELT_2026_11_22.read_text(encoding="utf-8"))
        raw["sample_mode"] = False
        full_file.write_text(json.dumps(raw), encoding="utf-8")

        inbox = self.tmp_dir / "m_inbox"
        logs = self.tmp_dir / "m_logs"
        with mock.patch.object(rm, "MISTRAL_INBOX_DIR", inbox), \
             mock.patch.object(rm, "LOG_DIR", logs), \
             mock.patch.object(rm, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.object(sys, "argv", ["run_mistral_research.py", "--input-json", str(full_file), "--structured", "--dry-run"]):
            rc = rm.main()

        self.assertEqual(rc, 0)
        # Output filename MUST be flagged "_full_dryrun_", NOT "_sample_dryrun_"!
        self.assertEqual(len(list(inbox.glob("*_full_dryrun_*.json"))), 1)
        self.assertEqual(len(list(inbox.glob("*_sample_dryrun_*.json"))), 0)


if __name__ == "__main__":
    unittest.main()
