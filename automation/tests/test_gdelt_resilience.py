"""Targeted Phase 1–2 tests for GDELT resilience, exact Retry-After deferral, and API isolation."""

from __future__ import annotations

import json
import os
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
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
from tests.helpers import OfflineTestCase, ensure_genai_types_importable


class GdeltResilienceTests(OfflineTestCase):
    def test_configurable_interval_and_backoff_with_acceptable_retry_after(self) -> None:
        settings = load_settings(self.tmp_dir)
        self.assertAlmostEqual(settings.gdelt_request_interval_sec, 5.5)

        with mock.patch.dict(os.environ, {"GDELT_REQUEST_INTERVAL_SEC": "7.25"}, clear=False):
            custom = load_settings(self.tmp_dir)
        self.assertAlmostEqual(custom.gdelt_request_interval_sec, 7.25)

        # Numeric parsing never shortens positive values; negative values normalize to 0.0
        self.assertEqual(parse_retry_after_seconds("12"), 12.0)
        self.assertEqual(parse_retry_after_seconds("120"), 120.0)
        self.assertEqual(parse_retry_after_seconds("-5"), 0.0)

        # HTTP-date parsing computes exact delta without shortening
        fixed_now = datetime(2026, 11, 27, 18, 0, 0, tzinfo=timezone.utc)
        target_15s = format_datetime(fixed_now + timedelta(seconds=15), usegmt=True)
        self.assertAlmostEqual(parse_retry_after_seconds(target_15s, now_fn=lambda: fixed_now) or 0.0, 15.0, places=1)
        past_date = format_datetime(fixed_now - timedelta(seconds=10), usegmt=True)
        self.assertEqual(parse_retry_after_seconds(past_date, now_fn=lambda: fixed_now), 0.0)

        # Within max_retry_after_sec (60s): waits exact Retry-After: 9, then exponential backoff 10.0, then 200 OK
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

    def test_retry_after_exceeding_max_wait_defers_without_shortening_or_premature_retry(self) -> None:
        """Phase 2 Fix: Never shorten server-requested Retry-After > max_retry_after_sec; stop and log gap."""
        settings = replace(load_settings(self.tmp_dir), gdelt_max_retry_after_sec=30.0, gdelt_max_retries=2)
        start_utc, end_utc, _, _ = compute_date_window(settings.tz)

        # 1) Numeric Retry-After: 120 (> 30s)
        sleeps: list[float] = []
        client = HttpClient(policy=build_gdelt_http_policy(settings), sleep_fn=sleeps.append)
        resp_long_num = mock.Mock(
            status_code=429,
            url="https://api.gdeltproject.org",
            headers={"Retry-After": "120"},
            text="Too Many Requests",
            content=b"Too Many Requests",
        )
        with mock.patch.object(client._session, "request", return_value=resp_long_num) as mr:
            collection = collect_gdelt_categories(
                [("Estonia", "q_ee")],
                start_utc,
                end_utc,
                settings=settings,
                client=client,
                sleep_fn=sleeps.append,
            )

        # Must stop after 1 attempt with ZERO sleeps (neither shortened 30s wait nor premature retry)
        self.assertEqual(mr.call_count, 1)
        self.assertEqual(sleeps, [])
        self.assertEqual(collection.unique_count, 0)
        self.assertTrue(collection.all_queries_failed)
        self.assertEqual(collection.diagnostics[0].status, "error_deferred_retry_after")
        self.assertEqual(collection.diagnostics[0].retry_after_used, 120.0)
        self.assertEqual(len(collection.coverage_gaps), 1)
        self.assertEqual(collection.coverage_gaps[0]["status"], "error_deferred_retry_after")
        self.assertEqual(collection.coverage_gaps[0]["retry_after_requested_sec"], 120.0)

        # 2) HTTP-date Retry-After ~90s in the future (> 30s max) -> also deferred without shortening
        future_http_date = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=90), usegmt=True)
        resp_long_date = mock.Mock(
            status_code=429,
            url="https://api.gdeltproject.org",
            headers={"Retry-After": future_http_date},
            text="Too Many Requests",
            content=b"Too Many Requests",
        )
        sleeps_date: list[float] = []
        client_date = HttpClient(policy=build_gdelt_http_policy(settings), sleep_fn=sleeps_date.append)
        with mock.patch.object(client_date._session, "request", return_value=resp_long_date) as mr2:
            res_date = collect_gdelt_query(
                "Latvia", start_utc, end_utc, "Latvia", settings=settings, client=client_date, sleep_fn=sleeps_date.append
            )
        self.assertEqual(mr2.call_count, 1)
        self.assertEqual(sleeps_date, [])
        self.assertEqual(res_date.status, "error_deferred_retry_after")
        self.assertGreater(res_date.diagnostic.retry_after_used or 0.0, 75.0)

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
        self.assertEqual(sleeps, [5.5, 5.5, 5.5])
        self.assertEqual(collection.unique_count, 1)
        self.assertEqual([g["category"] for g in collection.coverage_gaps], ["Estonia", "Russia"])
        self.assertEqual(collection.zero_result_categories, ["Latvia"])
        self.assertFalse(collection.all_queries_failed)

    def test_max_response_size_and_http_403_non_bypass(self) -> None:
        settings = replace(load_settings(self.tmp_dir), gdelt_max_response_bytes=120, gdelt_max_retries=1, gdelt_backoff_base_sec=0.0)
        start_utc, end_utc, _, _ = compute_date_window(settings.tz)

        client = HttpClient(policy=build_gdelt_http_policy(settings))
        big_cl = mock.Mock(status_code=200, url="https://api.gdeltproject.org", headers={"Content-Length": "999999"}, text="", content=b"")
        with mock.patch.object(client._session, "request", return_value=big_cl):
            res_big = collect_gdelt_query("Estonia", start_utc, end_utc, "Estonia", settings=settings, client=client)
        self.assertFalse(res_big.ok)
        self.assertEqual(res_big.status, "error_response_too_large")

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
        with ensure_genai_types_importable():
            self.assertEqual(build_gemini_http_options(90_000).retry_options.attempts, 1)


if __name__ == "__main__":
    unittest.main()
