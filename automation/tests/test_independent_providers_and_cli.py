"""Independent offline provider, replay, smoke-test, CLI compatibility, and rerun-safe path tests."""

from __future__ import annotations

import json
import os
import sys
import unittest
from unittest import mock

import run_gemini_research as rg
import run_mistral_research as rm
import test_mistral_connection as tmc
from tests.helpers import (
    DISCOVERY_PROMPT_MD,
    GDELT_2026_11_22,
    MISTRAL_SAMPLE_CANDS,
    MISTRAL_SAMPLE_STRUCTURED,
    OfflineTestCase,
)


class IndependentProvidersAndCLITests(OfflineTestCase):
    def test_mistral_replay_json_regression_on_local_sample(self) -> None:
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
                     str(MISTRAL_SAMPLE_CANDS),
                     "--replay-json",
                     str(MISTRAL_SAMPLE_STRUCTURED),
                 ],
             ):
            rc = rm.main()

        self.assertEqual(rc, 0)
        cons_files = [p for p in inbox.glob("*_local_validation_*.json") if "audit" not in p.name]
        self.assertEqual(len(cons_files), 1)
        cons = json.loads(cons_files[0].read_text(encoding="utf-8"))
        acc = cons["accounting"]
        self.assertTrue(acc["accounting_check_passed"])
        self.assertEqual(acc["total_input_candidates"], 8)
        self.assertEqual(acc["validated_count"], 8)
        self.assertEqual(acc["rejected_or_incomplete_count"], 0)
        self.assertEqual(acc["unprocessed_count"], 0)
        self.assertEqual(cons["summary_counts"]["relevance_overclaims_downgraded"], 2)

    def test_gemini_pipeline_independent_mocked_run(self) -> None:
        inbox = self.tmp_dir / "gemini_inbox"
        logs = self.tmp_dir / "logs"
        fake_client = mock.Mock()
        fake_client.models.generate_content.return_value = mock.Mock(
            text="## 1. Haftanın en önemli 5 kaynak keşfi\n- Mocked discovery entry"
        )
        with mock.patch.object(rg, "INBOX_DIR", inbox), \
             mock.patch.object(rg, "LOG_DIR", logs), \
             mock.patch.object(rg, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.object(rg, "load_dotenv"), \
             mock.patch.dict(os.environ, {"GEMINI_API_KEY": "FAKE_GEMINI_TEST_KEY"}, clear=False), \
             mock.patch.object(
                 rg,
                 "gdelt_search",
                 side_effect=[
                     [
                         {
                             "title": "Estonia language policy update",
                             "url": "https://err.ee/1600001",
                             "domain": "err.ee",
                             "language": "English",
                             "source_country": "Estonia",
                             "gdelt_seen_date": "20261127T080000Z",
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
                     "page_title": "Estonia language policy update",
                     "publisher_from_page": "ERR",
                     "publication_date_from_page": "2026-11-27",
                     "page_text_excerpt": "Estonia parliament policy update.",
                     "http_status": 200,
                 },
             ), \
             mock.patch.object(rg.genai, "Client", return_value=fake_client), \
             mock.patch("time.sleep"):
            rc = rg.main()

        self.assertEqual(rc, 0)
        self.assertEqual(len(list(inbox.glob("gdelt_candidates_*.json"))), 1)
        md_files = list(inbox.glob("gemini_raw_*.md"))
        self.assertEqual(len(md_files), 1)
        self.assertIn("Gemini Free-Tier OSINT Source Discovery", md_files[0].read_text(encoding="utf-8"))

    def test_mistral_connection_smoke_test_mocked(self) -> None:
        fake_env = self.tmp_dir / ".env"
        with mock.patch.object(tmc, "ENV_FILE", fake_env):
            self.assertEqual(tmc.main(), 2)  # Missing .env

        fake_env.write_text("MISTRAL_API_KEY=FAKE_MISTRAL_KEY_123\n", encoding="utf-8")
        body = json.dumps({
            "model": "ministral-3b-latest",
            "choices": [{"message": {"content": "MISTRAL_OK"}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
        })
        resp_ok = mock.Mock(
            status_code=200,
            url=tmc.ENDPOINT,
            headers={"Content-Type": "application/json"},
            text=body,
            content=body.encode("utf-8"),
        )
        with mock.patch.object(tmc, "ENV_FILE", fake_env), \
             mock.patch.dict(os.environ, {"MISTRAL_API_KEY": "FAKE_MISTRAL_KEY_123"}, clear=False), \
             mock.patch("requests.Session.request", return_value=resp_ok) as mr:
            rc = tmc.main()
        self.assertEqual(rc, 0)
        self.assertEqual(mr.call_count, 1)

    def test_cli_compatibility_and_exit_codes(self) -> None:
        logs = self.tmp_dir / "logs"
        with mock.patch.object(rm, "LOG_DIR", logs), \
             mock.patch.object(rm, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.object(sys, "argv", ["run_mistral_research.py"]):
            self.assertEqual(rm.main(), 2)

        with mock.patch.object(rm, "LOG_DIR", logs), \
             mock.patch.object(rm, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.object(
                 sys,
                 "argv",
                 ["run_mistral_research.py", "--input-json", str(self.tmp_dir / "does_not_exist.json")],
             ):
            self.assertEqual(rm.main(), 2)

        with mock.patch.object(sys, "argv", ["run_mistral_research.py"]):
            args = rm.parse_args()
        self.assertEqual(args.batch_size, rm.BATCH_SIZE_DEFAULT)
        self.assertEqual(args.max_tokens, rm.MAX_TOKENS_DEFAULT)
        self.assertEqual(args.max_total_cost, rm.MAX_TOTAL_COST_DEFAULT)

    def test_rerun_safe_output_naming(self) -> None:
        m_inbox = self.tmp_dir / "m_inbox"
        g_inbox = self.tmp_dir / "g_inbox"
        m_inbox.mkdir()
        g_inbox.mkdir()

        with mock.patch.object(rm, "MISTRAL_INBOX_DIR", m_inbox), mock.patch.object(rg, "INBOX_DIR", g_inbox):
            p1 = rm.output_path("test_prefix", "2026-11-27", "json")
            p1.write_text("{}", encoding="utf-8")
            p2 = rm.output_path("test_prefix", "2026-11-27", "json")
            self.assertNotEqual(p1, p2)
            self.assertIn("_rerun_", p2.name)

            gp1 = rg.output_path("gemini_raw", "2026-11-27", "md")
            gp1.write_text("# existing", encoding="utf-8")
            gp2 = rg.output_path("gemini_raw", "2026-11-27", "md")
            self.assertNotEqual(gp1, gp2)
            self.assertIn("_rerun_", gp2.name)

    def test_existing_json_schema_backward_compatibility(self) -> None:
        run_date, start_date, end_date, cands, total_pool = rm.load_candidates_from_json(GDELT_2026_11_22)
        self.assertEqual(run_date, "2026-11-22")
        self.assertEqual(start_date, "2026-11-16")
        self.assertEqual(end_date, "2026-11-22")
        self.assertEqual(len(cands), 77)
        self.assertEqual(total_pool, 77)
        cands = rm.assign_candidate_ids(cands)
        snap_first = rm.build_input_snapshot(cands[0])
        snap_last = rm.build_input_snapshot(cands[76])
        self.assertEqual(snap_first["page_access_verification_status"], "Partially verified")
        self.assertEqual(snap_last["page_access_verification_status"], "Not verified")


if __name__ == "__main__":
    unittest.main()
