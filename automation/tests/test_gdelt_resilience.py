"""Targeted Phase 1 tests for GDELT collector resilience, diagnostics, and independent API policies."""

from __future__ import annotations

import json
import os
import unittest
from dataclasses import replace
from unittest import mock

import requests
from osint_agent.config import compute_date_window, load_settings
from osint_agent.gdelt_collector import (
    GdeltQueryDiagnostic,
    GdeltQueryResult,
    collect_gdelt_categories,
    collect_gdelt_query,
)
from osint_agent.http_client import (
    HttpClient,
    build_gdelt_http_policy,
    build_gemini_http_options,
    build_llm_http_policy,
    parse_retry_after_seconds,
)
from tests.helpers import OfflineTestCase


class GdeltResilienceTests(OfflineTestCase):
    def test_configurable_interval_and_backoff_with_retry_after(self) -> None:
        settings = load_settings(self.tmp_dir)
        self.assertAlmostEqual(settings.gdelt_request_interval_sec, 5.5)

        with mock.patch.dict(os.environ, {"GDELT_REQUEST_INTERVAL_SEC": "7.25"}, clear=False):
            custom = load_settings(self.tmp_dir)
        self.assertAlmostEqual(custom.gdelt_request_interval_sec, 7.25)

        # Verify Retry-After parsing and clamping
        self.assertEqual(parse_retry_after_seconds("12", max_wait=60.0), 12.0)
        self.assertEqual(parse_retry_after_seconds("120", max_wait=30.0), 30.0)
        self.assertEqual(parse_retry_after_seconds("-5", max_wait=30.0), 0.0)

        # Simulate 429 (Retry-After: 9), then 429 (no header -> exponential backoff 5.0 * 2^1 = 10.0), then 200 OK
        r1 = mock.Mock(status_code=429, url="https://api.gdeltproject.org", headers={"Retry-After": "9"}, text="429", content=b"429")
        r2 = mock.Mock(status_code=429, url="https://api.gdeltproject.org", headers={}, text="429", content=b"429")
        payload_ok = json.dumps({"articles": [{"title": "OK item", "url": "https://err.ee/ok", "domain": "err.ee"}]})
        r3 = mock.Mock(status_code=200, url="https://api.gdeltproject.org", headers={"Content-Type": "application/json"}, text=payload_ok, content=payload_ok.encode())

        sleeps: list[float] = []
        client = HttpClient(policy=build_gdelt_http_policy(settings), sleep_fn=sleeps.append)
        start_utc, end_utc, _, _ = compute_date_window(settings.tz)

        with mock.patch.object(client._session, "request", side_effect=[r1, r2, r3]) as mr:
            res = collect_gdelt_query("Estonia", start_utc, end_utc, "Estonia", settings=settings, client=client, sleep_fn=sleeps.append)

        self.assertEqual(mr.call_count, 3)
        self.assertTrue(res.ok)
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.diagnostic.attempts, 3)
        self.assertEqual(res.diagnostic.retry_after_used, 9.0)
        self.assertEqual(sleeps, [9.0, 10.0])

    def test_inter_query_interval_and_explicit_coverage_gaps(self) -> None:
        settings = load_settings(self.tmp_dir)
        start_utc, end_utc, _, _ = compute_date_window(settings.tz)
        sleeps: list[float] = []
        searches = [
            ("Estonia", "q1"),
            ("Latvia", "q2"),
            ("Lithuania", "q3"),
            ("Russia", "q4"),
        ]

        def fake_query(_q, _s, _e, cat):
            if cat == "Estonia":
                return GdeltQueryResult([], GdeltQueryDiagnostic(cat, _q, "error_rate_limited", 429, 0, 3, error="HTTP 429"))
            if cat == "Latvia":
                return GdeltQueryResult([], GdeltQueryDiagnostic(cat, _q, "ok_empty", 200, 0, 1))
            if cat == "Lithuania":
                return GdeltQueryResult(
                    [{"title": "LT article", "url": "https://lrt.lt/1", "domain": "lrt.lt"}],
                    GdeltQueryDiagnostic(cat, _q, "ok", 200, 1, 1),
                )
            return GdeltQueryResult([], GdeltQueryDiagnostic(cat, _q, "error_timeout", None, 0, 3, error="Timeout"))

        collection = collect_gdelt_categories(
            searches,
            start_utc,
            end_utc,
            settings=settings,
            sleep_fn=sleeps.append,
            query_fn=fake_query,
        )
        # 4 queries -> 3 intervals of configurable 5.5s
        self.assertEqual(sleeps, [5.5, 5.5, 5.5])
        self.assertEqual(collection.unique_count, 1)
        self.assertEqual([g["category"] for g in collection.coverage_gaps], ["Estonia", "Russia"])
        self.assertEqual(collection.zero_result_categories, ["Latvia"])
        self.assertFalse(collection.all_queries_failed)

    def test_max_response_size_and_http_403_non_bypass(self) -> None:
        settings = replace(load_settings(self.tmp_dir), gdelt_max_response_bytes=120, gdelt_max_retries=1, gdelt_backoff_base_sec=0.0)
        start_utc, end_utc, _, _ = compute_date_window(settings.tz)

        # 1) Content-Length exceeding max_response_bytes is rejected cleanly
        client = HttpClient(policy=build_gdelt_http_policy(settings))
        big_cl = mock.Mock(status_code=200, url="https://api.gdeltproject.org", headers={"Content-Length": "999999"}, text="", content=b"")
        with mock.patch.object(client._session, "request", return_value=big_cl):
            res_big = collect_gdelt_query("Estonia", start_utc, end_utc, "Estonia", settings=settings, client=client)
        self.assertFalse(res_big.ok)
        self.assertEqual(res_big.status, "error_response_too_large")

        # 2) HTTP 403 is NEVER retried or bypassed (attempts == 1)
        resp_403 = mock.Mock(status_code=403, url="https://api.gdeltproject.org", headers={}, text="Forbidden WAF", content=b"Forbidden WAF")
        with mock.patch.object(client._session, "request", return_value=resp_403) as mr:
            res_403 = collect_gdelt_query("Estonia", start_utc, end_utc, "Estonia", settings=settings, client=client)
        self.assertEqual(mr.call_count, 1)
        self.assertFalse(res_403.ok)
        self.assertEqual(res_403.status, "error_http")
        self.assertEqual(res_403.diagnostic.http_status, 403)

    def test_timeout_and_malformed_json_in_gdelt_collector(self) -> None:
        settings = replace(load_settings(self.tmp_dir), gdelt_max_retries=1, gdelt_backoff_base_sec=0.0)
        start_utc, end_utc, _, _ = compute_date_window(settings.tz)
        client = HttpClient(policy=build_gdelt_http_policy(settings), sleep_fn=lambda _: None)

        with mock.patch.object(client._session, "request", side_effect=requests.Timeout("slow")) as mr:
            res_to = collect_gdelt_query("Estonia", start_utc, end_utc, "Estonia", settings=settings, client=client)
        self.assertEqual(mr.call_count, 2)
        self.assertEqual(res_to.status, "error_timeout")
        self.assertFalse(res_to.ok)

        bad_json_resp = mock.Mock(status_code=200, url="https://api.gdeltproject.org", headers={"Content-Type": "application/json"}, text="{bad", content=b"{bad")
        with mock.patch.object(client._session, "request", return_value=bad_json_resp):
            res_mj = collect_gdelt_query("Estonia", start_utc, end_utc, "Estonia", settings=settings, client=client)
        self.assertEqual(res_mj.status, "error_malformed_json")
        self.assertFalse(res_mj.ok)

    def test_explicit_timeout_passed_to_requests(self) -> None:
        settings = replace(load_settings(self.tmp_dir), gdelt_timeout_sec=21.5)
        client = HttpClient(policy=build_gdelt_http_policy(settings))
        ok_resp = mock.Mock(status_code=200, url="https://api.gdeltproject.org", headers={}, text='{"articles": []}', content=b'{"articles": []}')
        with mock.patch.object(client._session, "request", return_value=ok_resp) as mr:
            client.request("GET", "https://api.gdeltproject.org")
        self.assertEqual(mr.call_args.kwargs.get("timeout"), 21.5)
        self.assertEqual(build_llm_http_policy(settings).max_retries, 0)
        self.assertEqual(build_gemini_http_options(90_000).retry_options.attempts, 1)


if __name__ == "__main__":
    unittest.main()
