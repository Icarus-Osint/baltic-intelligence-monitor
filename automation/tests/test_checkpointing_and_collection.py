"""Tests for collection/analysis separation, atomic checkpointing, recovery, and provider independence."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import collect_osint_sources as cos
import run_gemini_research as rg
import run_mistral_research as rm
from osint_agent.gdelt_collector import GdeltQueryDiagnostic, GdeltQueryResult
from osint_agent.pipeline import write_json_atomic
from tests.helpers import AUTOMATION_DIR, DISCOVERY_PROMPT_MD, GDELT_2026_11_22, OfflineTestCase


class CheckpointingAndCollectionTests(OfflineTestCase):
    def test_collection_cli_works_without_llm_imports_or_api_keys(self) -> None:
        # Remove any existing LLM API keys inside test environment to prove collector needs ZERO LLM keys
        clean_env = {k: v for k, v in os.environ.items() if k not in ("GEMINI_API_KEY", "MISTRAL_API_KEY")}
        out_dir = self.tmp_dir / "collected"
        logs_dir = self.tmp_dir / "logs"

        # 1) Subprocess verification that google.genai is never imported by collect_osint_sources.py
        probe = (
            "import sys; sys.path.insert(0, r'" + str(AUTOMATION_DIR) + "'); "
            "import collect_osint_sources; "
            "assert 'google.genai' not in sys.modules, 'google.genai must not be imported!'; "
            "print('NO_LLM_IMPORTS_OK')"
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("NO_LLM_IMPORTS_OK", proc.stdout)

        # 2) Mocked GDELT + page inspection through collection-only CLI with zero LLM credentials
        sample_art = {
            "title": "Estonia language law update",
            "url": "https://err.ee/1601",
            "normalized_url": "https://err.ee/1601",
            "domain": "err.ee",
            "language": "English",
            "source_country": "Estonia",
            "gdelt_seen_date": "20261127T100000Z",
            "discovery_category": "Estonia",
        }
        body_ok = json.dumps({"articles": [sample_art]})
        html_ok = "<html><head><title>Estonia Law</title><meta property='og:site_name' content='ERR'></head><body><article>Estonia text</article></body></html>"

        def fake_request(_self, method=None, url="", **_kwargs):
            if "api.gdeltproject.org" in url:
                return mock.Mock(status_code=200, url=url, headers={"Content-Type": "application/json"}, text=body_ok, content=body_ok.encode())
            return mock.Mock(status_code=200, url=url, headers={"Content-Type": "text/html"}, text=html_ok, content=html_ok.encode())

        with mock.patch.dict(os.environ, clean_env, clear=True), \
             mock.patch("requests.Session.request", autospec=True, side_effect=fake_request), \
             mock.patch("time.sleep"), \
             mock.patch("osint_agent.pipeline.collect.load_queries_config", return_value=(("Estonia", "q_ee"),)), \
             mock.patch.object(cos, "load_settings") as mock_ls, \
             mock.patch.object(sys, "argv", ["collect_osint_sources.py", "--output-dir", str(out_dir)]):
            from osint_agent.config import load_settings as real_ls
            from dataclasses import replace

            base_cfg = real_ls(AUTOMATION_DIR)
            mock_ls.return_value = replace(base_cfg, log_dir=logs_dir, gdelt_request_interval_sec=0.0)
            rc = cos.main()

        self.assertEqual(rc, 0)
        checkpoints = list(out_dir.glob("gdelt_candidates_*.json"))
        self.assertEqual(len(checkpoints), 1)
        data = json.loads(checkpoints[0].read_text(encoding="utf-8"))
        self.assertEqual(data["schema_version"], "2.0")
        self.assertIn("collected_at", data)
        self.assertIn("collector_diagnostics", data)
        self.assertEqual(data["candidates"][0]["inspection_state"], "inspected")

    def test_independent_page_enrichment_via_enrich_json_skips_gdelt(self) -> None:
        raw_input = self.tmp_dir / "uninspected.json"
        raw_input.write_text(
            json.dumps({
                "run_date": "2026-11-27",
                "research_window": {"start": "2026-11-21", "end": "2026-11-27", "inclusive": True},
                "candidates": [
                    {"title": "Doc 1", "url": "https://err.ee/enrich-1", "domain": "err.ee"},
                    {"title": "Doc 2", "url": "https://lsm.lv/enrich-2", "domain": "lsm.lv"},
                ],
            }),
            encoding="utf-8",
        )
        out_dir = self.tmp_dir / "enriched_out"
        logs_dir = self.tmp_dir / "logs"

        with mock.patch("osint_agent.gdelt_collector.collect_gdelt_query", side_effect=AssertionError("GDELT must not be called")), \
             mock.patch(
                 "osint_agent.pipeline.collect.inspect_page_metadata",
                 side_effect=lambda item, settings=None: {
                     **item,
                     "inspection_state": "inspected",
                     "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
                     "http_status": 200,
                     "page_text_excerpt": "Enriched body",
                 },
             ), \
             mock.patch("time.sleep"), \
             mock.patch.object(cos, "load_settings") as mock_ls, \
             mock.patch.object(
                 sys,
                 "argv",
                 [
                     "collect_osint_sources.py",
                     "--enrich-json",
                     str(raw_input),
                     "--max-pages",
                     "1",
                     "--output-dir",
                     str(out_dir),
                 ],
             ):
            from osint_agent.config import load_settings as real_ls
            from dataclasses import replace

            mock_ls.return_value = replace(real_ls(AUTOMATION_DIR), log_dir=logs_dir)
            rc = cos.main()

        self.assertEqual(rc, 0)
        enriched_files = list(out_dir.glob("*_enriched_*.json"))
        self.assertEqual(len(enriched_files), 1)
        data = json.loads(enriched_files[0].read_text(encoding="utf-8"))
        self.assertEqual(data["candidates"][0]["inspection_state"], "inspected")
        self.assertEqual(data["candidates"][1]["inspection_state"], "not_inspected")
        self.assertEqual(data["candidates"][1]["page_access_status"], "Not inspected (beyond inspection limit)")

    def test_atomic_write_cleanup_on_interrupted_write(self) -> None:
        target = self.tmp_dir / "atomic_test.json"
        target.write_text('{"intact": true}', encoding="utf-8")

        with mock.patch("os.replace", side_effect=OSError("simulated crash during atomic replace")):
            with self.assertRaises(OSError):
                write_json_atomic(target, {"corrupt": True})

        # Original target MUST remain completely untouched and zero .tmp files left behind
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"intact": True})
        self.assertEqual(list(self.tmp_dir.glob("*.tmp")), [])

    def test_checkpoint_failure_prevents_gemini_and_mistral_llm_calls(self) -> None:
        inbox = self.tmp_dir / "inbox"
        logs = self.tmp_dir / "logs"

        # 1) Gemini MUST NOT instantiate Client or call LLM if checkpoint write fails
        with mock.patch.object(rg, "INBOX_DIR", inbox), \
             mock.patch.object(rg, "LOG_DIR", logs), \
             mock.patch.object(rg, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.object(rg, "load_dotenv"), \
             mock.patch.dict(os.environ, {"GEMINI_API_KEY": "FAKE_GEMINI_KEY"}, clear=False), \
             mock.patch.object(rg, "gdelt_search", side_effect=[[{"title": "T1", "url": "https://err.ee/1", "domain": "err.ee"}]] + [[]]*6), \
             mock.patch.object(rg, "inspect_page", side_effect=lambda c: {**c, "http_status": 200, "page_access_status": "HTTP 200; HTML fetched (automated inspection only)"}), \
             mock.patch.object(rg, "write_json_atomic", side_effect=OSError("checkpoint disk full")), \
             mock.patch.object(rg.genai, "Client") as mock_gemini, \
             mock.patch("time.sleep"):
            rc_gm = rg.main([])

        self.assertEqual(rc_gm, 4)
        self.assertEqual(mock_gemini.call_count, 0)

        # 2) Mistral --live-gdelt MUST NOT call run_mistral_completion if checkpoint write fails
        with mock.patch.object(rm, "MISTRAL_INBOX_DIR", inbox), \
             mock.patch.object(rm, "LOG_DIR", logs), \
             mock.patch.object(rm, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.object(rm, "load_dotenv"), \
             mock.patch.dict(os.environ, {"MISTRAL_API_KEY": "FAKE_MISTRAL_KEY"}, clear=False), \
             mock.patch.object(rm, "gdelt_search", side_effect=[[{"title": "T1", "url": "https://err.ee/1", "domain": "err.ee"}]] + [[]]*6), \
             mock.patch.object(rm, "inspect_page", side_effect=lambda c: {**c, "http_status": 200, "page_access_status": "HTTP 200; HTML fetched (automated inspection only)"}), \
             mock.patch.object(rm, "write_json_atomic", side_effect=OSError("checkpoint disk full")), \
             mock.patch.object(rm, "run_mistral_completion") as mock_mistral, \
             mock.patch("time.sleep"), \
             mock.patch.object(sys, "argv", ["run_mistral_research.py", "--live-gdelt", "--structured"]):
            rc_ms = rm.main()

        self.assertEqual(rc_ms, 4)
        self.assertEqual(mock_mistral.call_count, 0)

    def test_collection_success_preserved_when_llm_fails(self) -> None:
        inbox = self.tmp_dir / "inbox"
        logs = self.tmp_dir / "logs"

        # Gemini fails after collection -> checkpoint MUST survive with diagnostics, gaps, and candidates
        fake_client = mock.Mock()
        fake_client.models.generate_content.side_effect = RuntimeError("Gemini temporary outage")
        with mock.patch.object(rg, "INBOX_DIR", inbox), \
             mock.patch.object(rg, "LOG_DIR", logs), \
             mock.patch.object(rg, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.object(rg, "load_dotenv"), \
             mock.patch.dict(os.environ, {"GEMINI_API_KEY": "FAKE_GEMINI_KEY"}, clear=False), \
             mock.patch.object(
                 rg,
                 "gdelt_search",
                 side_effect=[
                     GdeltQueryResult([], GdeltQueryDiagnostic("Estonia", "q", "error_rate_limited", 429, 0, 1, error="429")),
                     GdeltQueryResult([], GdeltQueryDiagnostic("Latvia", "q", "ok_empty", 200, 0, 1)),
                     [{"title": "LT Survivor", "url": "https://lrt.lt/s1", "domain": "lrt.lt"}],
                     [],
                     [],
                     [],
                     [],
                 ],
             ), \
             mock.patch.object(rg, "inspect_page", side_effect=lambda c: {**c, "http_status": 200, "page_access_status": "HTTP 200; HTML fetched (automated inspection only)"}), \
             mock.patch.object(rg.genai, "Client", return_value=fake_client), \
             mock.patch("time.sleep"):
            rc = rg.main([])

        self.assertEqual(rc, 4)
        saved_files = list(inbox.glob("gdelt_candidates_*.json"))
        self.assertEqual(len(saved_files), 1)
        chk = json.loads(saved_files[0].read_text(encoding="utf-8"))
        self.assertEqual(len(chk["candidates"]), 1)
        self.assertEqual(chk["candidates"][0]["url"], "https://lrt.lt/s1")
        self.assertEqual(chk["coverage_gaps"][0]["category"], "Estonia")
        self.assertEqual(
            chk["zero_result_categories"],
            ["Latvia", "Russia", "Ukraine", "Regional actors", "De-Russification"],
        )
        self.assertNotIn("Estonia", chk["zero_result_categories"])

        # Mistral --live-gdelt saves raw checkpoint BEFORE calling Mistral, and failure preserves it without fallback
        inbox_m = self.tmp_dir / "m_inbox"
        with mock.patch.object(rm, "MISTRAL_INBOX_DIR", inbox_m), \
             mock.patch.object(rm, "LOG_DIR", logs), \
             mock.patch.object(rm, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.object(rm, "load_dotenv"), \
             mock.patch.dict(os.environ, {"MISTRAL_API_KEY": "FAKE_MISTRAL_KEY"}, clear=False), \
             mock.patch.object(rm, "gdelt_search", side_effect=[[{"title": "EE", "url": "https://err.ee/m1", "domain": "err.ee"}]] + [[]]*6), \
             mock.patch.object(rm, "inspect_page", side_effect=lambda c: {**c, "http_status": 200, "page_access_status": "HTTP 200; HTML fetched (automated inspection only)", "page_text_excerpt": "Estonia"}), \
             mock.patch.object(rm, "run_mistral_completion", return_value=(503, {}, "Service Unavailable")) as mr, \
             mock.patch("time.sleep"), \
             mock.patch.object(sys, "argv", ["run_mistral_research.py", "--live-gdelt", "--structured"]):
            rc_m = rm.main()

        self.assertEqual(rc_m, 4)
        self.assertEqual(mr.call_count, 1)  # Zero retries and zero paid fallback
        self.assertEqual(len(list(inbox_m.glob("gdelt_candidates_*.json"))), 1)

    def test_gemini_input_json_skips_gdelt_and_mistral_missing_key_isolation(self) -> None:
        inbox = self.tmp_dir / "g_inbox"
        logs = self.tmp_dir / "logs"
        fake_client = mock.Mock()
        fake_client.models.generate_content.return_value = mock.Mock(text="# Reused JSON Report")

        # Run Gemini directly on existing GDELT JSON without MISTRAL_API_KEY and without calling GDELT
        env_only_gemini = {k: v for k, v in os.environ.items() if k != "MISTRAL_API_KEY"}
        env_only_gemini["GEMINI_API_KEY"] = "FAKE_GEMINI_ONLY_KEY"
        with mock.patch.dict(os.environ, env_only_gemini, clear=True), \
             mock.patch.object(rg, "INBOX_DIR", inbox), \
             mock.patch.object(rg, "LOG_DIR", logs), \
             mock.patch.object(rg, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.object(rg, "load_dotenv"), \
             mock.patch.object(rg, "gdelt_search", side_effect=AssertionError("GDELT must not run with --input-json")), \
             mock.patch.object(rg, "inspect_page", side_effect=AssertionError("inspect_page must not run with --input-json")), \
             mock.patch.object(rg.genai, "Client", return_value=fake_client):
            rc = rg.main(["--input-json", str(GDELT_2026_11_22)])

        self.assertEqual(rc, 0)
        self.assertEqual(len(list(inbox.glob("gemini_raw_*.md"))), 1)
        # Gemini reused existing JSON so it didn't create a duplicate gdelt_candidates file
        self.assertEqual(len(list(inbox.glob("gdelt_candidates_*.json"))), 0)

        # Run Mistral on existing GDELT JSON without GEMINI_API_KEY and without calling GDELT
        m_inbox = self.tmp_dir / "m_dry_inbox"
        env_no_gemini = {k: v for k, v in os.environ.items() if k != "GEMINI_API_KEY"}
        with mock.patch.dict(os.environ, env_no_gemini, clear=True), \
             mock.patch.object(rm, "MISTRAL_INBOX_DIR", m_inbox), \
             mock.patch.object(rm, "LOG_DIR", logs), \
             mock.patch.object(rm, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.object(rm, "gdelt_search", side_effect=AssertionError("GDELT must not run with --input-json")), \
             mock.patch.object(sys, "argv", ["run_mistral_research.py", "--input-json", str(GDELT_2026_11_22), "--structured", "--dry-run"]):
            rc_m = rm.main()
        self.assertEqual(rc_m, 0)
        self.assertEqual(len(list(m_inbox.glob("*_dryrun_*.json"))), 1)


if __name__ == "__main__":
    unittest.main()
