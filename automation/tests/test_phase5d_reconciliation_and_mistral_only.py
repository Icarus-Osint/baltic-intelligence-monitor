"""Offline Phase 5D tests: geo quarantine, date provenance, relevance alignment, CSV blocking & Mistral-only mode."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from unittest import mock

import run_mistral_research as rm
from osint_agent.config import load_settings
from osint_agent.export import (
    EXPECTED_CSV_COLUMNS,
    export_reconciled_csv,
    render_consolidated_markdown,
    validate_csv_rows,
)
from osint_agent.validation import (
    align_relevance_explanation,
    evaluate_geographic_grounding,
    synthesize_consolidated_output,
    validate_event_date_provenance,
    validate_structured_batch,
)
from tests.helpers import AUTOMATION_DIR, DISCOVERY_PROMPT_MD, GDELT_2026_11_22, OfflineTestCase


def _sample_phase5d_candidates() -> list[dict]:
    return [
        {
            "candidate_id": "C003",
            "title": "Warning as weight - loss jabs putting Coventry recycling workers in real danger",
            "url": "https://www.coventrytelegraph.net/news/coventry-news/weight-loss-jabs-34971264",
            "final_url": "https://www.coventrytelegraph.net/news/coventry-news/weight-loss-jabs-34971264",
            "domain": "coventrytelegraph.net",
            "language": "English",
            "source_country": "United Kingdom",
            "gdelt_seen_date": "20261128T063000Z",
            "discovery_category": "Latvia",
            "inspection_state": "inspected",
            "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
            "page_title": "Warning as weight-loss jabs putting Coventry recycling workers in 'real danger'",
            "publisher_from_page": "Coventry Live",
            "publication_date_from_page": "2026-11-27T16:04:17Z",
            "page_text_excerpt": "Coventry recycling firm warned of needles; READ MORE: fugitive fleeing to Latvia.",
            "http_status": 200,
        },
        {
            "candidate_id": "C004",
            "title": "Po narušení lotyšského vzdušného priestoru neznámym dronom vzlietli stíhačky NATO",
            "url": "https://spravy.pozri.sk/clanok/po-naruseni-lotysskeho-1617009",
            "final_url": "https://spravy.pozri.sk/clanok/po-naruseni-lotysskeho-1617009",
            "domain": "spravy.pozri.sk",
            "language": "Slovak",
            "source_country": "Slovak Republic",
            "gdelt_seen_date": "20261128T063000Z",
            "discovery_category": "Latvia",
            "inspection_state": "inspected",
            "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
            "page_title": "Po narušení lotyšského vzdušného priestoru",
            "publisher_from_page": "Pozri.sk",
            "publication_date_from_page": "",
            "page_text_excerpt": "28.11.2026 (SITA.sk) - Stíhačky NATO vzlietli v Lotyšsku neďaleko hraníc s Ruskom.",
            "http_status": 200,
        },
        {
            "candidate_id": "C039",
            "title": "Почему русский есть , а латышского нет ? Девять депутатов Латвии призвали к ответу",
            "url": "https://inosmi.ru/20261124/latviya-281350143.html",
            "final_url": "",
            "domain": "inosmi.ru",
            "language": "Russian",
            "source_country": "Russia",
            "gdelt_seen_date": "20261124T074500Z",
            "discovery_category": "De-Russification",
            "inspection_state": "not_inspected",
            "page_access_status": "Not inspected (beyond inspection limit)",
            "page_title": "",
            "publisher_from_page": "",
            "publication_date_from_page": "",
            "page_text_excerpt": "",
            "http_status": None,
        },
        {
            "candidate_id": "C036",
            "title": "Igaunijas prezidente pārdzīvo par Narvu . Lietuvā tauta pierod pie 5 % aizsardzības budžeta",
            "url": "https://nra.lv/neatkariga/pasaule/535413-baltijas-valstis.htm",
            "final_url": "",
            "domain": "nra.lv",
            "language": "Latvian",
            "source_country": "Latvia",
            "gdelt_seen_date": "20261128T063000Z",
            "discovery_category": "De-Russification",
            "inspection_state": "not_inspected",
            "page_access_status": "Not inspected (beyond inspection limit)",
            "page_title": "",
            "publisher_from_page": "",
            "publication_date_from_page": "",
            "page_text_excerpt": "",
            "http_status": None,
        },
    ]


def _phase5d_model_payload() -> dict:
    return {
        "executive_summary": "Ham model özeti.",
        "official_document_gap_note": "Resmi belge yok.",
        "top_5_valuable_candidate_ids": ["C039", "C036", "C004"],
        "research_questions": ["Q1"],
        "verification_priorities": ["P1"],
        "records": [
            {
                "candidate_id": "C003",
                "normalized_title": "",
                "publisher": "Coventry Live",
                "event_date": "2026-11-27",
                "source_type": "News Article",
                "is_primary_official_document": False,
                "geographic_relevance": ["Latvia"],
                "page_access_verification_status": "Partially verified",
                "factual_claim_verification_status": "Pending Antigravity primary inspection",
                "content_summary": "Coventry'de tıbbi iğne uyarısı; yan bağlantıda Letonya geçiyor.",
                "thesis_relevance_tier": "Irrelevant",
                "thesis_relevance": "Atık yönetimi haberi, tezle ilgisiz.",
                "reliability_notes": "Yerel Birleşik Krallık basını.",
            },
            {
                "candidate_id": "C004",
                "normalized_title": "",
                "publisher": "Pozri.sk",
                "event_date": "2026-11-28",
                "source_type": "News Article",
                "is_primary_official_document": False,
                "geographic_relevance": ["Latvia", "Russia"],
                "page_access_verification_status": "Partially verified",
                "factual_claim_verification_status": "Pending Antigravity primary inspection",
                "content_summary": "Letonya hava sahası ihlali üzerine NATO uçakları kalktı.",
                "thesis_relevance_tier": "Background",
                "thesis_relevance": "Genel güvenlik bağlamı.",
                "reliability_notes": "Slovakça haber; 28.11.2026 metinde geçiyor.",
            },
            {
                "candidate_id": "C039",
                "normalized_title": "",
                "publisher": "inosmi.ru",
                "event_date": "2026-11-24",  # Uninspected GDELT seen_date must reset to Belirlenemedi!
                "source_type": "News Article",
                "is_primary_official_document": False,
                "geographic_relevance": ["Latvia"],
                "page_access_verification_status": "Not verified",
                "factual_claim_verification_status": "Pending Antigravity primary inspection",
                "content_summary": "Sayfa henüz otomatik olarak incelenmedi (denetim sınırı dışında); yalnızca GDELT başlığı mevcuttur.",
                "thesis_relevance_tier": "Direct",  # Overclaim on not_inspected -> capped Indirect!
                "thesis_relevance": "Tezi doğrudan desteklemektedir.",
                "reliability_notes": "Rus yayın organı.",
            },
            {
                "candidate_id": "C036",
                "normalized_title": "",
                "publisher": "nra.lv",
                "event_date": "2026-11-28",
                "source_type": "News Article",
                "is_primary_official_document": False,
                "geographic_relevance": ["Estonia", "Lithuania", "Latvia"],  # Publisher country Latvia ungrounded!
                "page_access_verification_status": "Not verified",
                "factual_claim_verification_status": "Pending Antigravity primary inspection",
                "content_summary": "Sayfa henüz otomatik olarak incelenmedi (denetim sınırı dışında); yalnızca GDELT başlığı mevcuttur.",
                "thesis_relevance_tier": "Indirect",
                "thesis_relevance": "Narva ve Litvanya savunma bütçesi karşılaştırması.",
                "reliability_notes": "Letonya basını.",
            },
        ],
    }


class Phase5DReconciliationAndMistralOnlyTests(OfflineTestCase):
    def test_geo_quarantine_publisher_country_guard_date_provenance_and_relevance_alignment(self) -> None:
        cands = _sample_phase5d_candidates()
        c036 = cands[3]

        grounded, quarantined, geo_errs, pub_flags = evaluate_geographic_grounding(
            ["Estonia", "Lithuania", "Latvia"],
            c036,
        )
        self.assertEqual(grounded, ["Estonia", "Lithuania"])
        self.assertEqual(quarantined, ["Latvia"])
        self.assertEqual(geo_errs, ["ungrounded_country:Latvia"])
        self.assertEqual(pub_flags, ["publisher_country_treated_as_article_geography:Latvia"])

        # Event date unit check: C004 evidenced by 28.11.2026 keeps 2026-11-28; C039 resets to Belirlenemedi
        self.assertEqual(validate_event_date_provenance("2026-11-28", cands[1])[0], "2026-11-28")
        ev_d, model_d, ed_corr, ed_flags = validate_event_date_provenance("2026-11-24", cands[2])
        self.assertEqual(ev_d, "Belirlenemedi")
        self.assertEqual(model_d, "2026-11-24")
        self.assertTrue(any("unverified_gdelt_seen_date" in c for c in ed_corr))
        self.assertEqual(ed_flags, ["event_date_inferred_without_evidence"])

        # Relevance explanation alignment
        aligned = align_relevance_explanation(
            "Tezi doğrudan desteklemektedir.",
            "Direct",
            "Indirect",
            "Ancak not_inspected.",
        )
        self.assertTrue(aligned.startswith("Nihai doğrulanmış düzey: Indirect (Dolaylı)."))
        self.assertIn("Tezi doğrudan desteklemektedir.", aligned)

        # Full batch validation + consolidation
        raw_text = json.dumps(_phase5d_model_payload(), ensure_ascii=False)
        out = validate_structured_batch(raw_text, "stop", cands, batch_index=1)
        self.assertEqual([r["candidate_id"] for r in out["validated_records"]], ["C003", "C004", "C039"])
        self.assertEqual([r["candidate_id"] for r in out["rejected_or_incomplete_records"]], ["C036"])
        self.assertFalse(out["audit"]["validation_passed"])
        self.assertIn("b1_r4:publisher_country_treated_as_article_geography:Latvia", out["audit"]["geographic_errors"])

        rej_36 = out["rejected_or_incomplete_records"][0]
        self.assertEqual(rej_36["geographic_relevance_model"], ["Estonia", "Lithuania", "Latvia"])
        self.assertEqual(rej_36["geographic_relevance_grounded"], ["Estonia", "Lithuania"])
        self.assertEqual(rej_36["quarantined_geographic_claims"], ["Latvia"])
        self.assertEqual(rej_36["raw_model_record"]["geographic_relevance"], ["Estonia", "Lithuania", "Latvia"])
        self.assertIn("publisher_country_treated_as_article_geography:Latvia", rej_36["hard_errors"])

        val_39 = [r for r in out["validated_records"] if r["candidate_id"] == "C039"][0]
        self.assertEqual(val_39["event_date"], "Belirlenemedi")
        self.assertEqual(val_39["event_date_model"], "2026-11-24")
        self.assertEqual(val_39["thesis_relevance_tier"], "Indirect")
        self.assertTrue(val_39["thesis_relevance"].startswith("Nihai doğrulanmış düzey: Indirect"))
        self.assertEqual(val_39["thesis_relevance_model"], "Tezi doğrudan desteklemektedir.")
        self.assertTrue(val_39["needs_review"])

        cons, audit = synthesize_consolidated_output(
            cands,
            [out],
            out["validated_records"],
            out["rejected_or_incomplete_records"],
            [],
            out["fabricated_outputs"],
            {
                "provider": "mistral",
                "execution_mode": "offline_replay",
                "run_date": "2026-11-28",
                "start_date": "2026-11-22",
                "end_date": "2026-11-28",
                "requested_model": "mistral-small-latest",
                "actual_model": "mistral-small-latest",
                "batch_size": 4,
                "planned_batch_count": 1,
                "max_total_cost_usd": 0.10,
            },
        )
        acc = cons["accounting"]
        self.assertTrue(acc["accounting_check_passed"])
        self.assertEqual(acc["total_input_candidates"], 4)
        self.assertEqual(acc["parsed_record_count"], 4)
        self.assertEqual(acc["validated_count"], 3)
        self.assertEqual(acc["clean_validated_count"], 2)
        self.assertEqual(acc["review_required_count"], 1)
        self.assertEqual(acc["rejected_or_incomplete_count"], 1)
        self.assertEqual(acc["unresolved_hard_error_count"], 1)
        self.assertEqual(acc["accounted_total"], 4)

        md = render_consolidated_markdown(cons, audit)
        self.assertIn("ayrıştırılan=`4`", md)
        self.assertIn("temiz=`2`", md)
        self.assertIn("inceleme_gerekli=`1`", md)
        self.assertIn("hard_hata=`1`", md)
        self.assertIn("Karantinadaki Coğrafi İddialar: `Latvia`", md)

    def test_csv_qa_blocks_unresolved_hard_error_and_quarantined_records(self) -> None:
        cands = _sample_phase5d_candidates()
        out = validate_structured_batch(json.dumps(_phase5d_model_payload(), ensure_ascii=False), "stop", cands, batch_index=1)
        cons, _ = synthesize_consolidated_output(
            cands,
            [out],
            out["validated_records"],
            out["rejected_or_incomplete_records"],
            [],
            [],
            {
                "provider": "mistral",
                "execution_mode": "offline_replay",
                "run_date": "2026-11-28",
                "start_date": "2026-11-22",
                "end_date": "2026-11-28",
                "requested_model": "mistral-small-latest",
                "actual_model": "mistral-small-latest",
                "batch_size": 4,
                "planned_batch_count": 1,
                "max_total_cost_usd": 0.10,
            },
        )
        rej = cons["rejected_or_incomplete_records"][0]
        bad_csv_row = {
            "Title": rej["original_title"],
            "Publisher": "nra.lv",
            "Country_or_Institution": "Latvia",
            "Publication_Date": "Belirlenemedi",
            "Event_Date": "Belirlenemedi",
            "URL": rej["original_url"],
            "Source_Type": "News Article",
            "Content_Summary": "Sayfa henüz incelenmedi.",
            "Research_Relevance": "Dolayli",
            "Thesis_Relevance": "Dolayli",
            "Reliability_Notes": "Unresolved",
            "Geographic_Category": "Estonia, Lithuania",
            "Research_Theme": "Defense & Minority",
            "Verification_Status": "Not verified",
            "Access_Status": "Not inspected",
            "hard_errors": rej["hard_errors"],
            "quarantined_geographic_claims": rej["quarantined_geographic_claims"],
        }
        # 1) Direct export_reconciled_csv rejects records with unresolved hard_errors / quarantine metadata
        with self.assertRaises(ValueError):
            export_reconciled_csv(
                [bad_csv_row],
                output_dir=self.tmp_dir / "csv_out",
                run_date="2026-11-28",
                tz=rm.TZ,
                inventory_data=cons,
            )

        # 2) validate_csv_rows rejects any CSV containing a rejected/hard-error URL from structured JSON
        rows = [
            list(EXPECTED_CSV_COLUMNS),
            [str(bad_csv_row.get(c, "")) for c in EXPECTED_CSV_COLUMNS],
        ]
        rep = validate_csv_rows(rows, inventory_data=cons)
        self.assertFalse(rep.ok)
        self.assertTrue(any("unresolved hard/quarantine errors" in e for e in rep.errors))

    def test_mistral_only_workflow_operates_without_gemini_sdk_or_credentials(self) -> None:
        cands = _sample_phase5d_candidates()
        chk_path = self.tmp_dir / "m5d_chk.json"
        replay_path = self.tmp_dir / "m5d_replay.json"
        out_dir = self.tmp_dir / "m5d_inbox"
        log_dir = self.tmp_dir / "m5d_logs"
        chk_path.write_text(
            json.dumps({
                "schema_version": "2.0",
                "run_date": "2026-11-28",
                "research_window": {"start": "2026-11-22", "end": "2026-11-28", "inclusive": True},
                "sample_mode": True,
                "total_pool_count": 52,
                "coverage_gaps": [{"category": "Estonia", "status": "error_rate_limited", "http_status": 429}],
                "candidates": cands,
            }),
            encoding="utf-8",
        )
        replay_path.write_text(json.dumps(_phase5d_model_payload(), ensure_ascii=False), encoding="utf-8")

        probe = f"""
import pathlib, sys
sys.path.insert(0, {repr(str(AUTOMATION_DIR))})
# Simulate requirements-core.txt environment: google.genai completely absent/unimportable!
sys.modules["google"] = None
sys.modules["google.genai"] = None

from unittest import mock
import collect_osint_sources as cos
import run_mistral_research as rm
import validate_osint_csv as voc

with mock.patch("requests.Session.request", side_effect=AssertionError("Offline probe must not call network")):
    # 1) Mistral self-test without Gemini SDK
    rc_st = rm.main_exit if hasattr(rm, "main_exit") else rm.run_self_test({repr(DISCOVERY_PROMPT_MD.read_text(encoding="utf-8"))})
    assert rc_st == 0, f"self-test failed: {{rc_st}}"

    # 2) Mistral offline dry-run without Gemini SDK or GEMINI_API_KEY
    with mock.patch.object(rm, "MISTRAL_INBOX_DIR", pathlib.Path({repr(str(out_dir))})), \\
         mock.patch.object(rm, "LOG_DIR", pathlib.Path({repr(str(log_dir))})), \\
         mock.patch.object(rm, "PROMPT_FILE", pathlib.Path({repr(str(DISCOVERY_PROMPT_MD))})):
        with mock.patch.object(sys, "argv", [
            "run_mistral_research.py",
            "--input-json", {repr(str(chk_path))},
            "--model", "mistral-small-latest",
            "--structured",
            "--batch-size", "4",
            "--max-tokens", "4500",
            "--max-total-cost", "0.10",
            "--dry-run",
        ]):
            rc_dry = rm.main()
        assert rc_dry == 0, f"dry-run failed: {{rc_dry}}"

        with mock.patch.object(sys, "argv", [
            "run_mistral_research.py",
            "--input-json", {repr(str(chk_path))},
            "--model", "mistral-small-latest",
            "--replay-json", {repr(str(replay_path))},
            "--max-total-cost", "0.10",
        ]):
            rc_rep = rm.main()
        assert rc_rep == 0, f"replay failed: {{rc_rep}}"

print("MISTRAL_ONLY_CORE_PROFILE_OK")
"""
        clean_env = {k: v for k, v in os.environ.items() if k not in ("GEMINI_API_KEY", "MISTRAL_API_KEY")}
        clean_env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=clean_env,
        )
        self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout}\nstderr={proc.stderr}")
        self.assertIn("MISTRAL_ONLY_CORE_PROFILE_OK", proc.stdout)
        dry_files = list(out_dir.glob("*_dryrun_*.json"))
        self.assertEqual(len(dry_files), 1)
        self.assertTrue(json.loads(dry_files[0].read_text(encoding="utf-8"))["all_batches_fit_within_ceiling"])
