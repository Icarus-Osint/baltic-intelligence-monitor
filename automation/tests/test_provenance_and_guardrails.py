"""Regression tests for provenance locking, accounting, guardrails, and verification separation."""

from __future__ import annotations

import json
import unittest

import run_mistral_research as rm
from tests.helpers import DISCOVERY_PROMPT_MD, OfflineTestCase


def _base_valid_record(cand_id: str, url: str, domain: str, **overrides) -> dict:
    rec = {
        "candidate_id": cand_id,
        "original_url": url,
        "final_url": url,
        "original_title": "Test Title",
        "normalized_title": "Test Title",
        "publisher": domain,
        "publisher_domain": domain,
        "publisher_country": "Latvia",
        "publication_language": "English",
        "publication_date": "2026-11-22",
        "event_date": "2026-11-22",
        "source_type": "News Article",
        "geographic_relevance": ["Latvia"],
        "page_access_verification_status": "Partially verified",
        "factual_claim_verification_status": rm.FACTUAL_CLAIM_VERIFICATION_DEFAULT,
        "verification_status": "Partially verified",
        "content_summary": "Saeima debated state language transition in Latvia.",
        "thesis_relevance_tier": "Indirect",
        "thesis_relevance": "Dolayli iliski.",
        "reliability_notes": "Automated pre-check only.",
    }
    rec.update(overrides)
    return rec


class ProvenanceAndGuardrailTests(OfflineTestCase):
    def test_existing_mistral_self_test_preserved(self) -> None:
        template = DISCOVERY_PROMPT_MD.read_text(encoding="utf-8")
        self.assertEqual(rm.run_self_test(template), 0)

    def test_provenance_locking_and_candidate_id_integrity(self) -> None:
        cands = rm.assign_candidate_ids([
            {
                "title": "Latvia school language reform debate",
                "url": "https://lsm.lv/article-1",
                "final_url": "https://lsm.lv/article-1",
                "domain": "lsm.lv",
                "language": "English",
                "source_country": "Latvia",
                "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
                "page_text_excerpt": "Saeima discussed Latvian language schools reform in Latvia.",
                "publication_date_from_page": "2026-11-22",
            },
            {
                "title": "Second candidate omitted by model",
                "url": "https://err.ee/article-2",
                "final_url": "https://err.ee/article-2",
                "domain": "err.ee",
                "language": "English",
                "source_country": "Estonia",
                "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
                "page_text_excerpt": "Estonia parliament discussed defense.",
                "publication_date_from_page": "2026-11-22",
            },
        ])
        payload = {
            "executive_summary": "Summary",
            "official_document_gap_note": "None",
            "research_questions": ["Q1"],
            "verification_priorities": ["P1"],
            "top_5_valuable_candidate_ids": ["C001"],
            "records": [
                _base_valid_record("C001", "https://lsm.lv/article-1", "lsm.lv"),
                _base_valid_record("C001", "https://lsm.lv/article-1", "lsm.lv"),
                _base_valid_record("C999", "https://fake.example/bad", "fake.example"),
            ],
        }
        out = rm.validate_structured_batch(json.dumps(payload), "stop", cands, batch_index=1)
        self.assertEqual(len(out["validated_records"]), 1)
        self.assertEqual(len(out["rejected_or_incomplete_records"]), 1)
        self.assertIn("C002", out["audit"]["missing_candidate_ids"])
        self.assertIn("C001", out["audit"]["duplicate_candidate_ids"])
        self.assertTrue(any("C999" in e for e in out["audit"]["candidate_id_errors"]))
        self.assertFalse(out["audit"]["validation_passed"])

    def test_mismatched_url_for_candidate_id_is_rejected(self) -> None:
        cands = rm.assign_candidate_ids([
            {
                "title": "Test source",
                "url": "https://err.ee/real",
                "final_url": "https://err.ee/real",
                "domain": "err.ee",
                "language": "English",
                "source_country": "Estonia",
                "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
                "page_text_excerpt": "Estonia news excerpt.",
                "publication_date_from_page": "2026-11-22",
            }
        ])
        payload = {
            "executive_summary": "Summary",
            "official_document_gap_note": "Gap",
            "research_questions": ["Q1"],
            "verification_priorities": ["P1"],
            "top_5_valuable_candidate_ids": ["C001"],
            "records": [_base_valid_record("C001", "https://err.ee/other", "err.ee", geographic_relevance=["Estonia"])],
        }
        out = rm.validate_structured_batch(json.dumps(payload), "stop", cands, batch_index=1)
        self.assertEqual(len(out["validated_records"]), 0)
        self.assertEqual(len(out["rejected_or_incomplete_records"]), 1)
        self.assertTrue(any("mismatched_url" in err for err in out["audit"]["url_provenance_errors"]))

    def test_zero_discard_accounting(self) -> None:
        selected = rm.assign_candidate_ids([
            {"url": "https://a.example/1", "title": "A"},
            {"url": "https://b.example/2", "title": "B"},
            {"url": "https://c.example/3", "title": "C"},
        ])
        val = [{"original_url": "https://a.example/1", "candidate_id": "C001"}]
        rej = [{"original_url": "https://b.example/2", "candidate_id": "C002"}]
        unp = [{"original_url": "https://c.example/3", "candidate_id": "C003"}]
        acc = rm.compute_accounting_summary(selected, val, rej, unp)
        self.assertTrue(acc["accounting_check_passed"])
        self.assertEqual(acc["total_input_candidates"], 3)
        self.assertEqual(acc["accounted_total"], 3)

        broken_acc = rm.compute_accounting_summary(selected, val, [], [])
        self.assertFalse(broken_acc["accounting_check_passed"])

    def test_four_tier_thesis_relevance_guardrails(self) -> None:
        # Lithuania article claiming Direct without Estonia/Latvia de-Russification evidence must be downgraded
        lt_cand = {
            "title": "Nowa telewizja na Litwie",
            "page_title": "Nowa telewizja na Litwie",
            "page_text_excerpt": "Polish-language television launch in Vilnius, Lithuania.",
        }
        tier, warnings, note = rm.evaluate_thesis_relevance_guardrail(lt_cand, "Direct")
        self.assertEqual(tier, "Indirect")
        self.assertTrue(any("baltic_overclaim_prevented" in w for w in warnings))
        self.assertIn("Indirect", note)

        # Estonia/Latvia + de-Russification policy evidence retains Direct
        lv_cand = {
            "title": "Latvia transitions Russian minority schools to Latvian language",
            "page_title": "Latvia language reform",
            "page_text_excerpt": "Saeima debated state language transition in Latvia.",
        }
        tier_ok, warnings_ok, _ = rm.evaluate_thesis_relevance_guardrail(lv_cand, "Direct")
        self.assertEqual(tier_ok, "Direct")
        self.assertEqual(warnings_ok, [])

        # Irrelevant and Background remain untouched
        self.assertEqual(rm.evaluate_thesis_relevance_guardrail(lt_cand, "Irrelevant")[0], "Irrelevant")
        self.assertEqual(rm.evaluate_thesis_relevance_guardrail(lt_cand, "Background")[0], "Background")

    def test_official_source_classification(self) -> None:
        for domain in ("valitsus.ee", "saeima.lv", "riigikogu.ee", "eur-lex.europa.eu", "nato.int"):
            self.assertTrue(rm.is_official_source_domain(domain), f"Expected official: {domain}")
        for domain in ("taz.de", "lsm.lv", "err.ee", "glavcom.ua", "kurierwilenski.lt"):
            self.assertFalse(rm.is_official_source_domain(domain), f"Expected non-official media: {domain}")

    def test_page_access_vs_factual_verification_separation(self) -> None:
        open_cand = {
            "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
            "page_text_excerpt": "Non-empty article text.",
        }
        blocked_cand = {
            "page_access_status": "HTTP 403; content not inspected",
            "page_text_excerpt": "",
        }
        self.assertEqual(rm.expected_page_access_verification_status(open_cand), "Partially verified")
        self.assertEqual(rm.expected_page_access_verification_status(blocked_cand), "Not verified")

        snap = rm.build_input_snapshot({"url": "https://err.ee/x", **open_cand})
        self.assertEqual(snap["factual_claim_verification_status"], rm.FACTUAL_CLAIM_VERIFICATION_DEFAULT)

        # Stage 1 MUST reject any model attempt to emit "Verified"
        cands = rm.assign_candidate_ids([
            {
                "title": "Estonia language debate",
                "url": "https://err.ee/x",
                "domain": "err.ee",
                "source_country": "Estonia",
                **open_cand,
                "publication_date_from_page": "2026-11-22",
            }
        ])
        payload = {
            "executive_summary": "Summary",
            "official_document_gap_note": "Gap",
            "research_questions": ["Q1"],
            "verification_priorities": ["P1"],
            "top_5_valuable_candidate_ids": ["C001"],
            "records": [
                _base_valid_record(
                    "C001",
                    "https://err.ee/x",
                    "err.ee",
                    geographic_relevance=["Estonia"],
                    page_access_verification_status="Verified",
                    verification_status="Verified",
                )
            ],
        }
        out = rm.validate_structured_batch(json.dumps(payload), "stop", cands, batch_index=1)
        self.assertEqual(len(out["validated_records"]), 0)
        self.assertEqual(len(out["rejected_or_incomplete_records"]), 1)
        self.assertTrue(any("invalid_page_access_status:Verified" in e for e in out["audit"]["verification_errors"]))


if __name__ == "__main__":
    unittest.main()
