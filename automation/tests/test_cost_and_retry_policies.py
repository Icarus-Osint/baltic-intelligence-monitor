"""Regression tests for cost ceilings, zero automatic LLM retries, and secret redaction."""

from __future__ import annotations

import json
import os
import sys
import unittest
from unittest import mock

import requests
import run_gemini_research as rg
import run_mistral_research as rm
import test_mistral_connection as tmc
from osint_agent.http_client import HttpClient, build_gemini_http_options, build_llm_http_policy
from osint_agent.config import load_settings
from tests.helpers import DISCOVERY_PROMPT_MD, GDELT_2026_11_22, OfflineTestCase, ensure_genai_types_importable


class CostAndRetryPolicyTests(OfflineTestCase):
    def test_dry_run_full_77_candidates_within_ceiling(self) -> None:
        inbox = self.tmp_dir / "mistral_inbox"
        logs = self.tmp_dir / "logs"
        with mock.patch.object(rm, "MISTRAL_INBOX_DIR", inbox), \
             mock.patch.object(rm, "LOG_DIR", logs), \
             mock.patch.object(rm, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.object(
                 sys,
                 "argv",
                 [
                     "run_mistral_research.py",
                     "--input-json",
                     str(GDELT_2026_11_22),
                     "--structured",
                     "--dry-run",
                 ],
             ):
            rc = rm.main()
        self.assertEqual(rc, 0)
        dry_files = list(inbox.glob("*_dryrun_*.json"))
        self.assertEqual(len(dry_files), 1)
        plan = json.loads(dry_files[0].read_text(encoding="utf-8"))
        self.assertEqual(plan["total_candidates"], 77)
        self.assertEqual(plan["planned_batches"], 13)
        self.assertTrue(plan["all_batches_fit_within_ceiling"])

    def test_dry_run_cost_ceiling_breach_exits_5(self) -> None:
        inbox = self.tmp_dir / "mistral_inbox"
        logs = self.tmp_dir / "logs"
        with mock.patch.object(rm, "MISTRAL_INBOX_DIR", inbox), \
             mock.patch.object(rm, "LOG_DIR", logs), \
             mock.patch.object(rm, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.object(
                 sys,
                 "argv",
                 [
                     "run_mistral_research.py",
                     "--input-json",
                     str(GDELT_2026_11_22),
                     "--structured",
                     "--dry-run",
                     "--max-total-cost",
                     "0.01",
                 ],
             ):
            rc = rm.main()
        self.assertEqual(rc, 5)

    def test_mistral_zero_automatic_retries_on_http_errors_and_timeout(self) -> None:
        secret = "FAKE_MISTRAL_SECRET_777"
        messages = [{"role": "user", "content": "test"}]

        with mock.patch("requests.Session.request", side_effect=requests.Timeout(f"timeout {secret}")) as mr:
            status, data, err = rm.run_mistral_completion(secret, "mistral-small-latest", messages, 100, True)
        self.assertEqual(mr.call_count, 1)
        self.assertEqual(status, 0)
        self.assertEqual(data, {})
        self.assertNotIn(secret, err)
        self.assertIn("[REDACTED]", err)

        for code in (429, 500):
            resp = mock.Mock(status_code=code, text=f"error {secret}", content=f"error {secret}".encode(), headers={})
            with mock.patch("requests.Session.request", return_value=resp) as mr:
                status, _, err = rm.run_mistral_completion(secret, "mistral-small-latest", messages, 100, True)
            self.assertEqual(mr.call_count, 1)
            self.assertEqual(status, code)
            self.assertNotIn(secret, err)

    def test_redact_helpers_mask_secrets(self) -> None:
        self.assertEqual(rm.redact("key=SECRET_ABC in trace", "SECRET_ABC"), "key=[REDACTED] in trace")
        self.assertEqual(tmc.redact("Bearer SECRET_XYZ", "SECRET_XYZ"), "Bearer [REDACTED]")

    def test_gemini_exception_logging_redacts_secret(self) -> None:
        """Resolved Phase 1 Defect #1: Gemini failures scrub secrets from logs and tracebacks."""
        inbox = self.tmp_dir / "gemini_inbox"
        logs = self.tmp_dir / "logs"
        fake_secret = "FAKE_GEMINI_SECRET_999"
        fake_client = mock.Mock()
        fake_client.models.generate_content.side_effect = RuntimeError(f"Auth failure key={fake_secret}")

        with mock.patch.object(rg, "INBOX_DIR", inbox), \
             mock.patch.object(rg, "LOG_DIR", logs), \
             mock.patch.object(rg, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.object(rg, "load_dotenv"), \
             mock.patch.dict(os.environ, {"GEMINI_API_KEY": fake_secret}, clear=False), \
             mock.patch.object(
                 rg,
                 "gdelt_search",
                 side_effect=[
                     [
                         {
                             "title": "Sample item",
                             "url": "https://err.ee/sample",
                             "domain": "err.ee",
                             "language": "English",
                             "source_country": "Estonia",
                             "gdelt_seen_date": "20261127T000000Z",
                             "discovery_category": "Estonia",
                         }
                     ]
                 ]
                 + [[] for _ in range(6)],
             ), \
             mock.patch.object(
                 rg,
                 "inspect_page",
                 side_effect=lambda c: {
                     **c,
                     "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
                     "page_text_excerpt": "Estonia sample",
                     "http_status": 200,
                 },
             ), \
             mock.patch.object(rg.genai, "Client", return_value=fake_client) as mock_ctor, \
             mock.patch("time.sleep"):
            rc = rg.main()

        self.assertEqual(rc, 4)
        # Verify Gemini client was initialized with SDK retries explicitly disabled (attempts=1)
        http_opts = mock_ctor.call_args.kwargs.get("http_options")
        self.assertIsNotNone(http_opts)
        self.assertEqual(http_opts.retry_options.attempts, 1)

        log_files = list(logs.glob("*.log"))
        self.assertTrue(log_files)
        log_text = log_files[0].read_text(encoding="utf-8")
        self.assertNotIn(fake_secret, log_text)
        self.assertIn("[REDACTED]", log_text)

    def test_llm_transport_policy_has_zero_retries(self) -> None:
        settings = load_settings(self.tmp_dir)
        policy = build_llm_http_policy(settings)
        self.assertEqual(policy.max_retries, 0)
        self.assertFalse(policy.respect_retry_after)
        self.assertEqual(policy.retry_on_statuses, frozenset())

        client = HttpClient(policy=policy)
        adapter = client._session.get_adapter("https://api.mistral.ai")
        self.assertEqual(adapter.max_retries.total, 0)

        with ensure_genai_types_importable():
            gemini_opts = build_gemini_http_options()
            self.assertEqual(gemini_opts.retry_options.attempts, 1)


if __name__ == "__main__":
    unittest.main()
