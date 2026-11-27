"""Mocked offline failure-mode tests (HTTP 429, 403, timeouts, malformed JSON, empty responses, partial failures)."""

from __future__ import annotations

import json
import os
import unittest
from unittest import mock

import requests
import run_gemini_research as rg
import run_mistral_research as rm
from tests.helpers import OfflineTestCase


class FailureModesMockedTests(OfflineTestCase):
    def test_http_403_page_not_bypassed_and_not_verified(self) -> None:
        resp_403 = mock.Mock(
            status_code=403,
            url="https://example.org/blocked",
            headers={"Content-Type": "text/html"},
            text="Forbidden DDoS-Guard",
        )
        with mock.patch("requests.get", return_value=resp_403) as mg:
            res = rm.inspect_page({"url": "https://example.org/blocked", "title": "Blocked"})
        self.assertEqual(mg.call_count, 1)
        self.assertEqual(res["http_status"], 403)
        self.assertEqual(res["page_access_status"], "HTTP 403; content not inspected")
        self.assertEqual(res["page_text_excerpt"], "")
        self.assertEqual(rm.expected_page_access_verification_status(res), "Not verified")

    def test_timeout_on_page_inspection(self) -> None:
        with mock.patch("requests.get", side_effect=requests.Timeout("read timed out")):
            res = rm.inspect_page({"url": "https://example.org/slow", "title": "Slow"})
        self.assertEqual(res["page_access_status"], "Request failed: Timeout")
        self.assertEqual(rm.expected_page_access_verification_status(res), "Not verified")

    def test_malformed_json_from_mistral_http_and_model_content(self) -> None:
        resp_bad = mock.Mock(status_code=200)
        resp_bad.json.side_effect = ValueError("Expecting value")
        with mock.patch("requests.post", return_value=resp_bad) as mp:
            status, data, err = rm.run_mistral_completion(
                "FAKE_KEY", "mistral-small-latest", [{"role": "user", "content": "hi"}], 100, True
            )
        self.assertEqual(mp.call_count, 1)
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

        # Simulate 1 category returning data while others return empty (partial coverage)
        with mock.patch.object(rg, "INBOX_DIR", inbox), \
             mock.patch.object(rg, "LOG_DIR", logs), \
             mock.patch.object(rg, "load_dotenv"), \
             mock.patch.dict(os.environ, {"GEMINI_API_KEY": "FAKE_GEMINI_TEST_KEY"}, clear=False), \
             mock.patch.object(
                 rg,
                 "gdelt_search",
                 side_effect=[
                     [],  # Estonia empty/failed
                     [],  # Latvia empty/failed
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
        self.assertEqual(len(list(inbox.glob("gdelt_candidates_*.json"))), 1)
        self.assertEqual(len(list(inbox.glob("gemini_raw_*.md"))), 1)

    @unittest.expectedFailure
    def test_known_defect_02_gdelt_429_distinguishable_from_empty_200(self) -> None:
        """Known Baseline Defect #2: gdelt_search returns [] identically for HTTP 429 and empty HTTP 200."""
        resp_429 = mock.Mock(status_code=429, text="Too Many Requests")
        resp_429.raise_for_status.side_effect = requests.HTTPError("429 Too Many Requests", response=resp_429)

        resp_200_empty = mock.Mock(status_code=200)
        resp_200_empty.raise_for_status.return_value = None
        resp_200_empty.json.return_value = {"articles": []}

        start_utc, end_utc, _, _ = rm.date_window()
        with mock.patch("requests.get", return_value=resp_429), mock.patch("time.sleep"):
            res_429 = rm.gdelt_search("Estonia", start_utc, end_utc, "Estonia")
        with mock.patch("requests.get", return_value=resp_200_empty), mock.patch("time.sleep"):
            res_200 = rm.gdelt_search("Estonia", start_utc, end_utc, "Estonia")

        # Must be distinguishable so failed queries are never reported as zero events
        self.assertNotEqual(res_429, res_200)

    @unittest.expectedFailure
    def test_known_defect_03_gdelt_json_records_coverage_gaps_and_uniform_schema(self) -> None:
        """Known Baseline Defect #3: gdelt JSON omits collector_diagnostics and leaves items beyond #60 with 7 keys."""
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
        self.assertIn("collector_diagnostics", saved)
        self.assertIn("page_access_status", saved["candidates"][61])

    @unittest.expectedFailure
    def test_known_defect_04_normalize_url_preserves_meaningful_query_params(self) -> None:
        """Known Baseline Defect #4: normalize_url strips ALL query parameters, colliding distinct legal URLs."""
        u1 = "https://eur-lex.europa.eu/legal-content/EN/TXT/HTML/?uri=CELEX:32023R0429&utm_source=x"
        u2 = "https://eur-lex.europa.eu/legal-content/EN/TXT/HTML/?uri=CELEX:32024R9999"
        self.assertNotEqual(rm.normalize_url(u1), rm.normalize_url(u2))


if __name__ == "__main__":
    unittest.main()
