"""Tests for CandidateRecord unified contract, legacy compatibility, and explicit duplicate accounting."""

from __future__ import annotations

import json
import unittest

import run_mistral_research as rm
from osint_agent.deduplicator import deduplicate_candidates
from osint_agent.models import (
    ALLOWED_INSPECTION_STATES,
    CandidateRecord,
    NOT_INSPECTED_BEYOND_LIMIT_STATUS,
    NOT_INSPECTED_STATUS,
    mark_not_inspected_beyond_limit,
)
from tests.helpers import GDELT_2026_11_22, OfflineTestCase


class ModelsAndDeduplicationTests(OfflineTestCase):
    def test_uniform_schema_legacy_compatibility_and_unknown_extras_preserved(self) -> None:
        # 1) Legacy 7-field record (uninspected)
        legacy_7 = {
            "title": "Legacy Item",
            "url": "https://err.ee/legacy?doc=7&utm_source=feed",
            "domain": "err.ee",
            "language": "",
            "source_country": "",
            "gdelt_seen_date": "20261122T090000Z",
            "discovery_category": "Estonia",
            "custom_legacy_tag": "preserve-me",
            "upstream_score": 42,
        }
        rec7 = CandidateRecord.from_dict(legacy_7)
        self.assertEqual(rec7.url, legacy_7["url"])
        self.assertNotIn("utm_source", rec7.normalized_url)
        self.assertEqual(rec7.language, "Unknown")
        self.assertEqual(rec7.source_country, "Unknown")
        self.assertEqual(rec7.inspection_state, "not_inspected")
        self.assertEqual(rec7.page_access_status, NOT_INSPECTED_STATUS)
        self.assertIsNone(rec7.http_status)

        d7 = rec7.to_dict()
        self.assertEqual(d7["custom_legacy_tag"], "preserve-me")
        self.assertEqual(d7["upstream_score"], 42)
        self.assertEqual(d7["url"], legacy_7["url"])

        beyond = mark_not_inspected_beyond_limit(legacy_7)
        self.assertEqual(beyond.inspection_state, "not_inspected")
        self.assertEqual(beyond.page_access_status, NOT_INSPECTED_BEYOND_LIMIT_STATUS)

        # 2) Legacy 15-field inspected HTTP 200 vs inaccessible HTTP 403
        rec_200 = CandidateRecord.from_dict({
            **legacy_7,
            "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
            "http_status": 200,
            "page_text_excerpt": "Estonia parliament text",
            "candidate_id": "C001",
        })
        rec_403 = CandidateRecord.from_dict({
            **legacy_7,
            "page_access_status": "HTTP 403; content not inspected",
            "http_status": 403,
            "candidate_id": "C002",
        })
        self.assertEqual(rec_200.inspection_state, "inspected")
        self.assertEqual(rec_403.inspection_state, "inaccessible")
        self.assertEqual(rec_200.candidate_id, "C001")
        self.assertIn(rec7.inspection_state, ALLOWED_INSPECTION_STATES)
        self.assertEqual(set(beyond.to_dict().keys()) - {"custom_legacy_tag", "upstream_score"}, set(rec_200.to_dict().keys()) - {"custom_legacy_tag", "upstream_score"})

    def test_baseline_77_json_loads_uniformly_via_mistral_loader(self) -> None:
        _, _, _, cands, total_pool, _ = rm.load_candidates_with_metadata(GDELT_2026_11_22)
        self.assertEqual(len(cands), 77)
        self.assertEqual(total_pool, 77)
        # Item #1 (inspected) and item #65 (legacy 7-field uninspected) now have identical field sets
        self.assertEqual(set(cands[0].keys()), set(cands[64].keys()))
        self.assertEqual(cands[64]["inspection_state"], "not_inspected")

    def test_explicit_duplicate_accounting_and_no_headline_merging(self) -> None:
        raw_items = [
            {
                "candidate_id": "C001",
                "title": "Baltic Security Joint Statement",
                "url": "https://err.ee/article?id=101&utm_source=rss",
                "domain": "err.ee",
                "discovery_category": "Estonia",
            },
            {
                "candidate_id": "C002",
                "title": "Baltic Security Joint Statement",
                "url": "https://err.ee/article?id=101&fbclid=xyz999",
                "domain": "err.ee",
                "discovery_category": "Regional actors",
            },
            {
                "candidate_id": "C003",
                "title": "Baltic Security Joint Statement",
                "url": "https://lsm.lv/article?id=202",
                "domain": "lsm.lv",
                "discovery_category": "Latvia",
            },
        ]
        res = deduplicate_candidates(raw_items)
        self.assertTrue(res.accounting_ok)
        self.assertEqual(res.raw_count, 3)
        self.assertEqual(res.unique_count, 2)
        self.assertEqual(res.duplicate_count, 1)

        # Distinct document with identical headline is RETAINED
        self.assertEqual([c.url for c in res.unique_candidates], [raw_items[0]["url"], raw_items[2]["url"]])
        self.assertEqual([c.candidate_id for c in res.unique_candidates], ["C001", "C003"])

        # Duplicate is explicitly logged & recorded with provenance rather than silently lost
        dup = res.duplicate_records[0]
        self.assertEqual(dup.duplicate_candidate_id, "C002")
        self.assertEqual(dup.duplicate_url, raw_items[1]["url"])
        self.assertEqual(dup.kept_candidate_id, "C001")
        self.assertEqual(dup.kept_url, raw_items[0]["url"])


if __name__ == "__main__":
    unittest.main()
