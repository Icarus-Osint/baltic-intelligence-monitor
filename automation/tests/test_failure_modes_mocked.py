"""Mocked offline failure-mode tests (HTTP 429, 403, timeouts, malformed JSON, empty responses, partial failures)."""

from __future__ import annotations

import json
import os
import unittest
from unittest import mock

import requests
import run_gemini_research as rg
import run_mistral_research as rm
from osint_agent.gdelt_collector import GdeltQueryDiagnostic, GdeltQueryResult
from tests.helpers import DISCOVERY_PROMPT_MD, OfflineTestCase


class FailureModesMockedTests(OfflineTestCase):
    def test_http_403_page_not_bypassed_and_not_verified(self) -> None:
        resp_403 = mock.Mock(
            status_code=403,
            url="https://example.org/blocked",
            headers={"Content-Type": "text/html"},
            text="Forbidden DDoS-Guard",
            content=b"Forbidden DDoS-Guard",
        )
        with mock.patch("requests.Session.request", return_value=resp_403) as mr:
            res = rm.inspect_page({"url": "https://example.org/blocked", "title": "Blocked"})
        self.assertEqual(mr.call_count, 1)
        self.assertEqual(res["http_status"], 403)
        self.assertEqual(res["page_access_status"], "HTTP 403; content not inspected")
        self.assertEqual(res["page_text_excerpt"], "")
        self.assertEqual(rm.expected_page_access_verification_status(res), "Not verified")

    def test_timeout_on_page_inspection(self) -> None:
        with mock.patch("requests.Session.request", side_effect=requests.Timeout("read timed out")):
            res = rm.inspect_page({"url": "https://example.org/slow", "title": "Slow"})
        self.assertEqual(res["page_access_status"], "Request failed: Timeout")
        self.assertEqual(rm.expected_page_access_verification_status(res), "Not verified")

    def test_malformed_json_from_mistral_http_and_model_content(self) -> None:
        resp_bad = mock.Mock(
            status_code=200,
            url=rm.MISTRAL_ENDPOINT,
            headers={"Content-Type": "application/json"},
            text="{not valid json",
            content=b"{not valid json",
        )
        with mock.patch("requests.Session.request", return_value=resp_bad) as mr:
            status, data, err = rm.run_mistral_completion(
                "FAKE_KEY", "mistral-small-latest", [{"role": "user", "content": "hi"}], 100, True
            )
        self.assertEqual(mr.call_count, 1)
        self.assertEqual(status, 200)
        self.assertEqual(data, {})
        self.assertIn("Invalid JSON response", err)

        cands = rm.assign_candidate_ids([{"url": "https://err.ee/1", "title": "T"}])
        out = rm.validate_structured_batch("{broken json", "stop", cands, batch_index=1)
        self.assertTrue(out["audit"]["malformed_json"])
        self.assertEqual(len(out["validated_records"]), 0)
        self.assertEqual(len(out["rejected_or_incomplete_records"]), 1)

    def test_gemini_empty_successful_response_exits_4(self) -> None:
        inbox = self.tmp_dir / "gemini_inbox"
        logs = self.tmp_dir / "logs"
        fake_client = mock.Mock()
        fake_client.models.generate_content.return_value = mock.Mock(text="   ")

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
                             "title": "Estonia sample",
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
                     "http_status": 200,
                 },
             ), \
             mock.patch.object(rg.genai, "Client", return_value=fake_client), \
             mock.patch("time.sleep"):
            rc = rg.main()

        self.assertEqual(rc, 4)
        self.assertEqual(len(list(inbox.glob("gdelt_candidates_*.json"))), 1)
        self.assertEqual(len(list(inbox.glob("gemini_raw_*.md"))), 0)

    def test_partial_collector_failure_gemini_preserves_surviving_categories(self) -> None:
        inbox = self.tmp_dir / "gemini_inbox"
        logs = self.tmp_dir / "logs"
        fake_client = mock.Mock()
        fake_client.models.generate_content.return_value = mock.Mock(text="# Mock Report\nOK")

        with mock.patch.object(rg, "INBOX_DIR", inbox), \
             mock.patch.object(rg, "LOG_DIR", logs), \
             mock.patch.object(rg, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.object(rg, "load_dotenv"), \
             mock.patch.dict(os.environ, {"GEMINI_API_KEY": "FAKE_GEMINI_TEST_KEY"}, clear=False), \
             mock.patch.object(
                 rg,
                 "gdelt_search",
                 side_effect=[
                     GdeltQueryResult([], GdeltQueryDiagnostic("Estonia", "q", "error_rate_limited", 429, 0, 3, error="HTTP 429")),
                     [],
                     [
                         {
                             "title": "Lithuania item",
                             "url": "https://lrt.lt/item-1",
                             "domain": "lrt.lt",
                             "language": "English",
                             "source_country": "Lithuania",
                             "gdelt_seen_date": "20261127T000000Z",
                             "discovery_category": "Lithuania",
                         }
                     ],
                     [],
                     [],
                     [],
                     [],
                 ],
             ), \
             mock.patch.object(
                 rg,
                 "inspect_page",
                 side_effect=lambda c: {
                     **c,
                     "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
                     "http_status": 200,
                 },
             ), \
             mock.patch.object(rg.genai, "Client", return_value=fake_client), \
             mock.patch("time.sleep"):
            rc = rg.main()

        self.assertEqual(rc, 0)
        cand_files = list(inbox.glob("gdelt_candidates_*.json"))
        self.assertEqual(len(cand_files), 1)
        self.assertEqual(len(list(inbox.glob("gemini_raw_*.md"))), 1)
        saved = json.loads(cand_files[0].read_text(encoding="utf-8"))
        self.assertEqual(len(saved["coverage_gaps"]), 1)
        self.assertEqual(saved["coverage_gaps"][0]["category"], "Estonia")
        self.assertEqual(saved["coverage_gaps"][0]["status"], "error_rate_limited")

    def test_gdelt_429_distinguishable_from_empty_200(self) -> None:
        """Resolved Phase 1 Defect #2: HTTP 429 and empty HTTP 200 produce distinct statuses."""
        resp_429 = mock.Mock(status_code=429, url="https://api.gdeltproject.org", headers={}, text="Too Many Requests", content=b"Too Many Requests")
        resp_200_empty = mock.Mock(status_code=200, url="https://api.gdeltproject.org", headers={"Content-Type": "application/json"}, text='{"articles": []}', content=b'{"articles": []}')

        start_utc, end_utc, _, _ = rm.date_window()
        with mock.patch("requests.Session.request", return_value=resp_429), mock.patch("time.sleep"):
            res_429 = rm.gdelt_search("Estonia", start_utc, end_utc, "Estonia")
        with mock.patch("requests.Session.request", return_value=resp_200_empty), mock.patch("time.sleep"):
            res_200 = rm.gdelt_search("Estonia", start_utc, end_utc, "Estonia")

        self.assertNotEqual(res_429.status, res_200.status)
        self.assertEqual(res_429.status, "error_rate_limited")
        self.assertFalse(res_429.ok)
        self.assertEqual(res_200.status, "ok_empty")
        self.assertTrue(res_200.ok)

    def test_gdelt_json_records_coverage_gaps_and_diagnostics(self) -> None:
        """Resolved Phase 1 part of Defect #3: collector_diagnostics and coverage_gaps are saved."""
        inbox = self.tmp_dir / "gemini_inbox"
        logs = self.tmp_dir / "logs"
        fake_client = mock.Mock()
        fake_client.models.generate_content.return_value = mock.Mock(text="# Mock Report\nOK")

        cands = [
            {
                "title": f"Item {i}",
                "url": f"https://example.org/item-{i}",
                "domain": "example.org",
                "language": "English",
                "source_country": "Lithuania",
                "gdelt_seen_date": "20261127T000000Z",
                "discovery_category": "Lithuania",
            }
            for i in range(1, 5)
        ]

        with mock.patch.object(rg, "INBOX_DIR", inbox), \
             mock.patch.object(rg, "LOG_DIR", logs), \
             mock.patch.object(rg, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.object(rg, "load_dotenv"), \
             mock.patch.dict(os.environ, {"GEMINI_API_KEY": "FAKE_GEMINI_TEST_KEY"}, clear=False), \
             mock.patch.object(
                 rg,
                 "gdelt_search",
                 side_effect=[
                     GdeltQueryResult([], GdeltQueryDiagnostic("Estonia", "q", "error_rate_limited", 429, 0, 3, error="HTTP 429")),
                     GdeltQueryResult([], GdeltQueryDiagnostic("Latvia", "q", "ok_empty", 200, 0, 1)),
                     GdeltQueryResult(cands, GdeltQueryDiagnostic("Lithuania", "q", "ok", 200, 4, 1)),
                     GdeltQueryResult([], GdeltQueryDiagnostic("Russia", "q", "error_timeout", None, 0, 3, error="Timeout")),
                     GdeltQueryResult([], GdeltQueryDiagnostic("Ukraine", "q", "ok_empty", 200, 0, 1)),
                     GdeltQueryResult([], GdeltQueryDiagnostic("Regional actors", "q", "ok_empty", 200, 0, 1)),
                     GdeltQueryResult([], GdeltQueryDiagnostic("De-Russification", "q", "ok_empty", 200, 0, 1)),
                 ],
             ), \
             mock.patch.object(
                 rg,
                 "inspect_page",
                 side_effect=lambda c: {
                     **c,
                     "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
                     "http_status": 200,
                 },
             ), \
             mock.patch.object(rg.genai, "Client", return_value=fake_client), \
             mock.patch("time.sleep"):
            rc = rg.main()

        self.assertEqual(rc, 0)
        saved = json.loads(list(inbox.glob("gdelt_candidates_*.json"))[0].read_text(encoding="utf-8"))
        self.assertIn("collector_diagnostics", saved)
        self.assertIn("coverage_gaps", saved)
        self.assertEqual([g["category"] for g in saved["coverage_gaps"]], ["Estonia", "Russia"])
        self.assertIn("Latvia", saved["collector_diagnostics"]["zero_result_categories"])

    def test_phase2_candidate_schema_uniform_beyond_inspection_limit(self) -> None:
        """Resolved Phase 2 Requirement: items beyond MAX_PAGES_TO_INSPECT share complete uniform CandidateRecord schema."""
        inbox = self.tmp_dir / "gemini_inbox"
        logs = self.tmp_dir / "logs"
        fake_client = mock.Mock()
        fake_client.models.generate_content.return_value = mock.Mock(text="# Mock Report\nOK")

        cands = [
            {
                "title": f"Item {i}",
                "url": f"https://example.org/item-{i}",
                "domain": "example.org",
                "language": "English",
                "source_country": "Lithuania",
                "gdelt_seen_date": "20261127T000000Z",
                "discovery_category": "Lithuania",
            }
            for i in range(1, 63)
        ]

        with mock.patch.object(rg, "INBOX_DIR", inbox), \
             mock.patch.object(rg, "LOG_DIR", logs), \
             mock.patch.object(rg, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.object(rg, "load_dotenv"), \
             mock.patch.dict(os.environ, {"GEMINI_API_KEY": "FAKE_GEMINI_TEST_KEY"}, clear=False), \
             mock.patch.object(rg, "gdelt_search", side_effect=[[], [], cands, [], [], [], []]), \
             mock.patch.object(
                 rg,
                 "inspect_page",
                 side_effect=lambda c: {
                     **c,
                     "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
                     "http_status": 200,
                 },
             ), \
             mock.patch.object(rg.genai, "Client", return_value=fake_client), \
             mock.patch("time.sleep"):
            rc = rg.main()

        self.assertEqual(rc, 0)
        saved = json.loads(list(inbox.glob("gdelt_candidates_*.json"))[0].read_text(encoding="utf-8"))
        first_keys = set(saved["candidates"][0].keys())
        beyond_item = saved["candidates"][61]
        self.assertEqual(set(beyond_item.keys()), first_keys)
        self.assertEqual(beyond_item["inspection_state"], "not_inspected")
        self.assertEqual(beyond_item["page_access_status"], "Not inspected (beyond inspection limit)")
        self.assertIsNone(beyond_item["http_status"])
        self.assertEqual(saved["candidates"][0]["inspection_state"], "inspected")

    def test_normalize_url_preserves_meaningful_query_params(self) -> None:
        """Resolved Phase 1 Defect #4: normalize_url strips tracking params but keeps document IDs."""
        u1 = "https://eur-lex.europa.eu/legal-content/EN/TXT/HTML/?uri=CELEX:32023R0429&utm_source=x"
        u2 = "https://eur-lex.europa.eu/legal-content/EN/TXT/HTML/?uri=CELEX:32024R9999"
        n1 = rm.normalize_url(u1)
        n2 = rm.normalize_url(u2)
        self.assertNotEqual(n1, n2)
        self.assertIn("uri=CELEX%3A32023R0429", n1)
        self.assertNotIn("utm_source", n1)


if __name__ == "__main__":
    unittest.main()
