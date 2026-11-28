"""Regression tests for Phase 2 data integrity review fixes completed before Phase 3."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path
from unittest import mock

import run_gemini_research as rg
import run_mistral_research as rm
from osint_agent.config import compute_date_window, load_settings
from osint_agent.deduplicator import deduplicate_candidates
from osint_agent.export import render_consolidated_markdown
from osint_agent.gdelt_collector import (
    GdeltCollectionResult,
    GdeltQueryDiagnostic,
    GdeltQueryResult,
    collect_gdelt_categories,
)
from osint_agent.http_client import HttpClient, build_gdelt_http_policy
from osint_agent.pipeline import (
    build_checkpoint_payload,
    enrich_candidates,
    execute_batched_structured_pipeline,
    load_checkpoint_candidates,
    select_stratified_sample,
)
from tests.helpers import DISCOVERY_PROMPT_MD, OfflineTestCase


class Phase2IntegrityFixesTests(OfflineTestCase):
    def test_endpoint_wide_retry_after_deferral_skips_subsequent_queries(self) -> None:
        settings = replace(
            load_settings(self.tmp_dir),
            gdelt_max_retry_after_sec=30.0,
            gdelt_max_retries=2,
            gdelt_request_interval_sec=5.5,
        )
        start_utc, end_utc, _, _ = compute_date_window(settings.tz)

        # 1) HttpClient directly enforces endpoint deferral until Retry-After window expires
        clock_now = [1000.0]
        sleeps: list[float] = []
        client = HttpClient(
            policy=build_gdelt_http_policy(settings),
            sleep_fn=sleeps.append,
            clock_fn=lambda: clock_now[0],
        )
        resp_429 = mock.Mock(
            status_code=429,
            url=settings.gdelt_url,
            headers={"Retry-After": "120"},
            text="Too Many Requests",
            content=b"Too Many Requests",
        )
        resp_ok = mock.Mock(
            status_code=200,
            url=settings.gdelt_url,
            headers={"Content-Type": "application/json"},
            text='{"articles": []}',
            content=b'{"articles": []}',
        )

        with mock.patch.object(client._session, "request", side_effect=[resp_429, resp_ok]) as mr:
            r1 = client.request("GET", settings.gdelt_url, params={"query": "q1"})
            clock_now[0] = 1005.0  # Only 5s elapsed of 120s server deferral -> must skip immediately
            r2 = client.request("GET", settings.gdelt_url, params={"query": "q2"})
            clock_now[0] = 1125.0  # Full 125s elapsed (> 120s) -> allowed again
            r3 = client.request("GET", settings.gdelt_url, params={"query": "q3"})

        self.assertEqual(mr.call_count, 2)  # r2 did NOT hit the endpoint prematurely
        self.assertEqual(sleeps, [])
        self.assertEqual(r1.error_type, "deferred_retry_after")
        self.assertEqual(r2.error_type, "deferred_retry_after")
        self.assertEqual(r2.attempts, 0)
        self.assertEqual(r2.retry_after_used, 120.0)
        self.assertTrue(r3.ok)

        # 2) Across collect_gdelt_categories: category 1 deferral stops remaining categories cleanly
        cat_client = HttpClient(policy=build_gdelt_http_policy(settings), sleep_fn=sleeps.append)
        searches = [("Estonia", "q1"), ("Latvia", "q2"), ("Lithuania", "q3")]
        with mock.patch.object(cat_client._session, "request", return_value=resp_429) as mr2:
            collection = collect_gdelt_categories(
                searches,
                start_utc,
                end_utc,
                settings=settings,
                client=cat_client,
                sleep_fn=sleeps.append,
            )

        self.assertEqual(mr2.call_count, 1)  # Only category 1 called endpoint
        self.assertEqual(sleeps, [])  # Zero premature intervals after deferral triggered
        self.assertTrue(collection.all_queries_failed)
        self.assertEqual([d.status for d in collection.diagnostics], [
            "error_deferred_retry_after",
            "error_deferred_retry_after",
            "error_deferred_retry_after",
        ])
        self.assertEqual([d.attempts for d in collection.diagnostics], [1, 0, 0])
        self.assertEqual(len(collection.coverage_gaps), 3)

    def test_dedup_retains_metadata_and_checkpoint_retains_overflow_candidates(self) -> None:
        settings = replace(load_settings(self.tmp_dir), max_unique_candidates=2, gdelt_request_interval_sec=0.0)
        start_utc, end_utc, start_date, end_date = compute_date_window(settings.tz)

        raw_items = [
            {
                "title": "Doc 1",
                "url": "https://err.ee/1?utm_source=a",
                "domain": "err.ee",
                "language": "Estonian",
                "sourcecountry": "Estonia",
                "seendate": "20261127T010000Z",
            },
            {
                "title": "Doc 1 Duplicate Variant",
                "url": "https://err.ee/1?fbclid=b",
                "domain": "err.ee",
                "language": "English",
                "sourcecountry": "Finland",
                "seendate": "20261127T020000Z",
            },
            {
                "title": "Doc 2",
                "url": "https://lsm.lv/2",
                "domain": "lsm.lv",
                "language": "Latvian",
                "sourcecountry": "Latvia",
                "seendate": "20261127T030000Z",
            },
            {
                "title": "Doc 3 Overflow",
                "url": "https://lrt.lt/3",
                "domain": "lrt.lt",
                "language": "Lithuanian",
                "sourcecountry": "Lithuania",
                "seendate": "20261127T040000Z",
            },
        ]

        # Check deduplication preserves duplicate discovery provenance fields
        dedup = deduplicate_candidates([
            {
                "candidate_id": "C001",
                "title": "Doc 1",
                "url": raw_items[0]["url"],
                "domain": "err.ee",
                "language": "Estonian",
                "source_country": "Estonia",
                "gdelt_seen_date": "20261127T010000Z",
                "discovery_category": "Estonia",
            },
            {
                "candidate_id": "C002",
                "title": "Doc 1 Duplicate Variant",
                "url": raw_items[1]["url"],
                "domain": "err.ee",
                "language": "English",
                "source_country": "Finland",
                "gdelt_seen_date": "20261127T020000Z",
                "discovery_category": "Latvia",
            },
        ])
        self.assertEqual(dedup.duplicate_count, 1)
        dup = dedup.duplicate_records[0]
        self.assertEqual(dup.domain, "err.ee")
        self.assertEqual(dup.language, "English")
        self.assertEqual(dup.source_country, "Finland")
        self.assertEqual(dup.gdelt_seen_date, "20261127T020000Z")
        self.assertEqual(dup.discovery_category, "Latvia")

        # Check collection cap preserves overflow_candidates in GdeltCollectionResult and checkpoint payload
        collection = collect_gdelt_categories(
            [("Estonia", "q")],
            start_utc,
            end_utc,
            settings=settings,
            query_fn=lambda *_a: GdeltQueryResult(
                [
                    {
                        "title": it["title"],
                        "url": it["url"],
                        "domain": it["domain"],
                        "language": it["language"],
                        "source_country": it["sourcecountry"],
                        "gdelt_seen_date": it["seendate"],
                        "discovery_category": "Estonia",
                    }
                    for it in raw_items
                ],
                GdeltQueryDiagnostic("Estonia", "q", "ok", 200, len(raw_items), 1),
            ),
        )
        self.assertEqual(collection.unique_count, 2)
        self.assertEqual(collection.truncated_by_pool_cap, 1)
        self.assertEqual(len(collection.overflow_candidates), 1)
        self.assertEqual(collection.overflow_candidates[0]["url"], "https://lrt.lt/3")

        payload = build_checkpoint_payload(
            candidates=collection.candidates,
            collection=collection,
            run_date=end_date,
            start_date=start_date,
            end_date=end_date,
            settings=settings,
        )
        self.assertIn("overflow_candidates", payload)
        self.assertEqual(len(payload["overflow_candidates"]), 1)
        self.assertEqual(payload["overflow_candidates"][0]["url"], "https://lrt.lt/3")
        # Candidate IDs are assigned deterministically in raw checkpoint too
        self.assertEqual([c["candidate_id"] for c in payload["candidates"]], ["C001", "C002"])

    def test_candidate_id_stability_across_enrichment_sampling_analysis_and_export(self) -> None:
        settings = load_settings(self.tmp_dir)
        start_utc, end_utc, start_date, end_date = compute_date_window(settings.tz)
        articles = [
            {
                "title": "Estonia minority language transition law",
                "url": "https://err.ee/id-1",
                "domain": "err.ee",
                "language": "English",
                "source_country": "Estonia",
                "gdelt_seen_date": "20261127T010000Z",
                "discovery_category": "Estonia",
            },
            {
                "title": "Lithuania general budget vote",
                "url": "https://lrt.lt/id-2",
                "domain": "lrt.lt",
                "language": "English",
                "source_country": "Lithuania",
                "gdelt_seen_date": "20261127T020000Z",
                "discovery_category": "Lithuania",
            },
            {
                "title": "Latvia Russian minority schools transition",
                "url": "https://lsm.lv/id-3",
                "domain": "lsm.lv",
                "language": "English",
                "source_country": "Latvia",
                "gdelt_seen_date": "20261127T030000Z",
                "discovery_category": "De-Russification",
            },
        ]
        collection = GdeltCollectionResult(candidates=articles, raw_count=3, unique_count=3, duplicate_count=0)
        enriched = enrich_candidates(
            collection.candidates,
            settings=settings,
            max_pages=2,
            inspect_fn=lambda c: {
                **c,
                "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
                "page_text_excerpt": f"Body of {c['title']}",
                "http_status": 200,
                "publication_date_from_page": "2026-11-27",
            },
            sleep_fn=lambda _: None,
        )
        self.assertEqual([c["candidate_id"] for c in enriched], ["C001", "C002", "C003"])
        self.assertEqual(enriched[2]["inspection_state"], "not_inspected")

        chk_path = self.tmp_dir / "chk_stable_ids.json"
        chk_payload = build_checkpoint_payload(
            candidates=enriched,
            collection=collection,
            run_date=end_date,
            start_date=start_date,
            end_date=end_date,
            settings=settings,
        )
        chk_path.write_text(json.dumps(chk_payload), encoding="utf-8")

        _, loaded = load_checkpoint_candidates(chk_path)
        self.assertEqual([c["candidate_id"] for c in loaded], ["C001", "C002", "C003"])

        # Stratified sampling selects De-Russification C003 first -> C003 must NEVER be renumbered to C001!
        sampled = select_stratified_sample(loaded, 2)
        sampled_ids = [c["candidate_id"] for c in sampled]
        self.assertIn("C003", sampled_ids)

        def mock_reply(_m, _b, b_cands):
            recs = [
                {
                    "candidate_id": c["candidate_id"],
                    "publisher": c["domain"],
                    "event_date": "2026-11-27",
                    "source_type": "News Article",
                    "is_primary_official_document": False,
                    "geographic_relevance": [c["source_country"]],
                    "page_access_verification_status": (
                        "Partially verified" if c["candidate_id"] in ("C001", "C002") else "Not verified"
                    ),
                    "content_summary": (
                        f"Text summary for {c['candidate_id']}"
                        if c["candidate_id"] in ("C001", "C002")
                        else "Sayfa içeriğine otomatik erişilemedi; yalnızca GDELT başlığı mevcuttur."
                    ),
                    "thesis_relevance_tier": "Direct" if c["candidate_id"] in ("C001", "C003") else "Indirect",
                    "thesis_relevance": "Test relevance.",
                    "reliability_notes": "Test note.",
                }
                for c in b_cands
            ]
            body = {
                "executive_summary": "Parity test.",
                "official_document_gap_note": "None.",
                "records": recs,
                "top_5_valuable_candidate_ids": sampled_ids,
                "research_questions": ["Q1"],
                "verification_priorities": ["P1"],
            }
            return (
                200,
                {
                    "model": "mistral-small-latest",
                    "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(body)}}],
                    "usage": {"prompt_tokens": 200, "completion_tokens": 150, "total_tokens": 350},
                },
                "",
            )

        cons, _aud, rc = execute_batched_structured_pipeline(
            template=DISCOVERY_PROMPT_MD.read_text(encoding="utf-8"),
            selected=sampled,
            start_date=start_date,
            end_date=end_date,
            run_date=end_date,
            model="mistral-small-latest",
            batch_size=6,
            max_tokens=4500,
            max_total_cost=0.10,
            batch_dir=self.tmp_dir / "batches_stable",
            completion_fn=mock_reply,
            mode_label="StableID",
            input_label=str(chk_path),
            total_pool_count=len(loaded),
            is_sample=True,
            coverage_gaps=[{"category": "Russia", "status": "error_timeout", "http_status": None, "error": "Timeout"}],
        )
        self.assertEqual(rc, 0)
        self.assertEqual([r["candidate_id"] for r in cons["validated_records"]], sampled_ids)
        self.assertEqual(cons["meta"]["coverage_gaps"][0]["category"], "Russia")

    def test_checkpoint_coverage_gaps_preserved_through_gemini_and_mistral_cli(self) -> None:
        chk_file = self.tmp_dir / "chk_with_gaps.json"
        chk_file.write_text(
            json.dumps({
                "run_date": "2026-11-27",
                "research_window": {"start": "2026-11-21", "end": "2026-11-27", "inclusive": True},
                "sample_mode": False,
                "total_pool_count": 1,
                "coverage_gaps": [
                    {"category": "Russia", "status": "error_deferred_retry_after", "http_status": 429, "retry_after_requested_sec": 120.0}
                ],
                "candidates": [
                    {
                        "candidate_id": "C001",
                        "title": "Estonia school transition",
                        "url": "https://err.ee/gap-1",
                        "domain": "err.ee",
                        "language": "English",
                        "source_country": "Estonia",
                        "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
                        "page_text_excerpt": "Estonia Russian school language reform in Tallinn.",
                        "publication_date_from_page": "2026-11-27",
                        "http_status": 200,
                    }
                ],
            }),
            encoding="utf-8",
        )
        replay_file = self.tmp_dir / "replay_ok.json"
        replay_file.write_text(
            json.dumps({
                "executive_summary": "Summary",
                "official_document_gap_note": "None",
                "records": [
                    {
                        "candidate_id": "C001",
                        "publisher": "ERR",
                        "event_date": "2026-11-27",
                        "source_type": "News Article",
                        "is_primary_official_document": False,
                        "geographic_relevance": ["Estonia"],
                        "page_access_verification_status": "Partially verified",
                        "content_summary": "School language transition report.",
                        "thesis_relevance_tier": "Direct",
                        "thesis_relevance": "Direct policy coverage.",
                        "reliability_notes": "Verify official Riigikogu text.",
                    }
                ],
                "top_5_valuable_candidate_ids": ["C001"],
                "research_questions": ["Q1"],
                "verification_priorities": ["P1"],
            }),
            encoding="utf-8",
        )

        inbox = self.tmp_dir / "inbox_gap"
        logs = self.tmp_dir / "logs"
        with mock.patch.object(rg, "INBOX_DIR", inbox), \
             mock.patch.object(rg, "LOG_DIR", logs), \
             mock.patch.object(rg, "PROMPT_FILE", DISCOVERY_PROMPT_MD):
            rc = rg.main([
                "--input-json", str(chk_file),
                "--replay-json", str(replay_file),
                "--structured",
            ])
        self.assertEqual(rc, 0)
        audit_file = [p for p in inbox.glob("*_audit_*.json")][0]
        md_file = [p for p in inbox.glob("*.md")][0]
        audit_data = json.loads(audit_file.read_text(encoding="utf-8"))
        self.assertEqual(audit_data["meta"]["coverage_gaps"][0]["category"], "Russia")
        self.assertIn("GDELT Kapsam Boşlukları", md_file.read_text(encoding="utf-8"))
        md_direct = render_consolidated_markdown(
            json.loads([p for p in inbox.glob("*_local_validation_*.json") if "audit" not in p.name][0].read_text(encoding="utf-8")),
            audit_data,
        )
        self.assertIn("error_deferred_retry_after", md_direct)
