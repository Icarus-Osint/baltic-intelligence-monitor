"""Targeted Phase 1 tests for URL integrity, document identifiers, and non-title deduplication."""

from __future__ import annotations

import unittest

from osint_agent.config import compute_date_window, load_settings
from osint_agent.gdelt_collector import GdeltQueryDiagnostic, GdeltQueryResult, collect_gdelt_categories
from osint_agent.url_utils import normalize_url_for_comparison
from tests.helpers import OfflineTestCase


class UrlIntegrityTests(OfflineTestCase):
    def test_distinct_eurlex_document_ids_remain_distinct(self) -> None:
        u_2023 = "https://eur-lex.europa.eu/legal-content/EN/TXT/HTML/?uri=CELEX:32023R0429"
        u_2026 = "https://eur-lex.europa.eu/legal-content/EN/TXT/HTML/?uri=CELEX:32026R0101"
        n_2023 = normalize_url_for_comparison(u_2023)
        n_2026 = normalize_url_for_comparison(u_2026)
        self.assertNotEqual(n_2023, n_2026)
        self.assertEqual(
            n_2023,
            normalize_url_for_comparison(f"{u_2023}&utm_source=newsletter&fbclid=ABC#sec2"),
        )

    def test_parliamentary_urls_and_query_parameters_preserved(self) -> None:
        saeima_a = "https://titania.saeima.lv/LIVS15/saeimalivs15.nsf/0/doc?OpenDocument&id=1111"
        saeima_b = "https://titania.saeima.lv/LIVS15/saeimalivs15.nsf/0/doc?OpenDocument&id=2222"
        self.assertNotEqual(normalize_url_for_comparison(saeima_a), normalize_url_for_comparison(saeima_b))

        riigi_a = "https://www.riigikogu.ee/tegevus/eelnoud/eelnou/abc?page=1&custom_token=foo"
        riigi_b = "https://www.riigikogu.ee/tegevus/eelnoud/eelnou/abc?page=2&custom_token=foo"
        self.assertNotEqual(normalize_url_for_comparison(riigi_a), normalize_url_for_comparison(riigi_b))

        # Repeated query parameters must be retained cleanly
        rep_a = "https://e-seimas.lrs.lt/portal/legalAct/lt/TAD/TAIS.1?tag=security&tag=language&utm_medium=social"
        rep_b = "https://e-seimas.lrs.lt/portal/legalAct/lt/TAD/TAIS.1?tag=security&gclid=999"
        self.assertNotEqual(normalize_url_for_comparison(rep_a), normalize_url_for_comparison(rep_b))
        norm_rep_a = normalize_url_for_comparison(rep_a)
        self.assertIn("tag=security", norm_rep_a)
        self.assertIn("tag=language", norm_rep_a)
        self.assertNotIn("utm_medium", norm_rep_a)

    def test_raw_urls_preserved_and_similar_headlines_not_discarded(self) -> None:
        settings = load_settings(self.tmp_dir)
        start_utc, end_utc, _, _ = compute_date_window(settings.tz)

        # Two distinct official/news URLs sharing identical headlines MUST both survive deduplication,
        # while a pure tracking-parameter variant collapses onto the first record with raw URL intact.
        raw_first = "https://www.err.ee/1600001?id=10&utm_source=rss"
        raw_tracking_dup = "https://www.err.ee/1600001?id=10&fbclid=xyz123#top"
        raw_distinct_same_title = "https://www.lsm.lv/raksts/2026?doc=20"

        items = [
            {"title": "Baltic ministers issue joint statement", "url": raw_first, "domain": "err.ee"},
            {"title": "Baltic ministers issue joint statement", "url": raw_tracking_dup, "domain": "err.ee"},
            {"title": "Baltic ministers issue joint statement", "url": raw_distinct_same_title, "domain": "lsm.lv"},
        ]

        res = collect_gdelt_categories(
            [("Estonia", "q")],
            start_utc,
            end_utc,
            settings=settings,
            sleep_fn=lambda _: None,
            query_fn=lambda _q, _s, _e, c: GdeltQueryResult(
                items, GdeltQueryDiagnostic(c, _q, "ok", 200, len(items), 1)
            ),
        )
        self.assertEqual(res.raw_count, 3)
        self.assertEqual(res.duplicate_count, 1)
        self.assertEqual(res.unique_count, 2)
        urls = [c["url"] for c in res.candidates]
        self.assertEqual(urls, [raw_first, raw_distinct_same_title])
        # Normalized key exists separately without overwriting the original URL
        self.assertNotEqual(res.candidates[0]["url"], res.candidates[0]["normalized_url"])
        self.assertIn("utm_source=rss", res.candidates[0]["url"])
        self.assertNotIn("utm_source", res.candidates[0]["normalized_url"])


if __name__ == "__main__":
    unittest.main()
