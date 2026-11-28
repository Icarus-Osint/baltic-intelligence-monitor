"""Offline QA tests for the 15-column CSV validator, safe exporter, formula protection, and cross-format checks."""

from __future__ import annotations

import csv
import io
import json
import os
import subprocess
import sys
from unittest import mock

import validate_osint_csv as voc
from osint_agent.config import load_settings
from osint_agent.export import (
    EXPECTED_CSV_COLUMNS,
    export_reconciled_csv,
    sanitize_csv_cell,
    validate_csv_file,
    validate_csv_rows,
    verify_cross_format_integrity,
)
from tests.helpers import AUTOMATION_DIR, CSV_2026_11_22, GDELT_2026_11_22, OfflineTestCase


def _sample_csv_row(**overrides: str) -> dict[str, str]:
    base = {
        "Title": "Estonia debates language policy transition",
        "Publisher": "ERR News",
        "Country_or_Institution": "Estonia",
        "Publication_Date": "2026-11-22",
        "Event_Date": "2026-11-22",
        "URL": "https://err.ee/source-1",
        "Source_Type": "Secondary",
        "Content_Summary": "Estonian parliament discussed minority language transition timeline.",
        "Research_Relevance": "Direct language policy monitoring.",
        "Thesis_Relevance": "Core Estonia de-Russification case evidence.",
        "Reliability_Notes": "Source identity & full text verified live (Open); Riigikogu record Not independently cross-checked.",
        "Geographic_Category": "Estonia",
        "Research_Theme": "De-Russification",
        "Verification_Status": "Verified",
        "Access_Status": "Open",
    }
    base.update(overrides)
    return base


class CsvQaAndCrossFormatTests(OfflineTestCase):
    def test_baseline_and_sanitized_csv_pass_with_cli_and_no_llm_imports(self) -> None:
        # Subprocess proves validate_osint_csv never imports Gemini SDK or Mistral provider
        code = "\n".join([
            "import sys",
            f"sys.path.insert(0, {repr(str(AUTOMATION_DIR))})",
            "import validate_osint_csv",
            "assert 'google.genai' not in sys.modules",
            "assert 'osint_agent.providers.gemini' not in sys.modules",
            "assert 'osint_agent.providers.mistral' not in sys.modules",
            "print('CSV_CLI_NO_LLM_IMPORTS_OK')",
        ])
        proc = subprocess.run(
            [sys.executable, "-B", "-c", code],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

        report_out = self.tmp_dir / "csv_qa_report.json"
        rc = voc.main([
            "--csv", str(CSV_2026_11_22),
            "--inventory-json", str(GDELT_2026_11_22),
            "--report-json", str(report_out),
        ])
        self.assertEqual(rc, 0)
        rep = json.loads(report_out.read_text(encoding="utf-8"))
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["row_count"], 20)
        self.assertEqual(rep["errors"], [])

    def test_schema_order_encoding_dates_duplicates_urls_and_contradictions(self) -> None:
        inventory = {
            "research_window": {"start": "2026-11-16", "end": "2026-11-22"},
            "coverage_gaps": [{"category": "Russia", "status": "error_rate_limited"}],
            "duplicate_candidates": [{"duplicate_url": "https://err.ee/dup"}],
            "overflow_candidates": [{"url": "https://err.ee/overflow"}],
            "candidates": [
                {"candidate_id": "C001", "url": "https://err.ee/source-1"},
                {"candidate_id": "C002", "url": "https://err.ee/source-2"},
            ],
        }

        # 1) Header mismatch & empty required cell & date inversion & impossible calendar date
        bad_header = list(EXPECTED_CSV_COLUMNS)
        bad_header[0], bad_header[1] = bad_header[1], bad_header[0]
        row1 = [
            _sample_csv_row(
                Publication_Date="2026-11-20",
                Event_Date="2026-11-25",  # Event_Date after Publication_Date
                Content_Summary="",  # Missing required field
            )[c]
            for c in EXPECTED_CSV_COLUMNS
        ]
        rep_bad = validate_csv_rows([bad_header, row1], inventory_data=inventory)
        self.assertFalse(rep_bad.ok)
        self.assertTrue(any("Header schema/order mismatch" in e for e in rep_bad.errors))
        self.assertTrue(any("empty required field 'Content_Summary'" in e for e in rep_bad.errors))
        self.assertTrue(any("later than Publication_Date" in e for e in rep_bad.errors))
        self.assertEqual(rep_bad.coverage_gaps[0]["category"], "Russia")

        # 2) Invalid calendar date, prohibited URL, normalized duplicate, unknown inventory URL, blocked+Verified
        r_dup1 = _sample_csv_row(
            URL="https://err.ee/source-1?utm_source=rss",
            Event_Date="2026-02-30",  # Impossible calendar date
        )
        r_dup2 = _sample_csv_row(
            URL="https://err.ee/source-1?fbclid=xyz999",  # Normalized duplicate of r_dup1!
            Verification_Status="Verified",
            Access_Status="HTTP 403 / Blocked",  # Contradicts Verified!
        )
        r_proxy = _sample_csv_row(
            URL="https://vertexaisearch.cloud.google.com/grounding-api-redirect/ABC",  # Prohibited proxy URL + not in inventory
            Publication_Date="GDELT görüldü: 2026-11-22",
            Verification_Status="Verified",  # Cannot rely on GDELT seen date when Verified!
            Reliability_Notes="Pending Antigravity primary inspection",  # Forbidden Stage 1 note on Verified!
        )
        rows = [list(EXPECTED_CSV_COLUMNS)] + [
            [rec[c] for c in EXPECTED_CSV_COLUMNS] for rec in (r_dup1, r_dup2, r_proxy)
        ]
        rep_complex = validate_csv_rows(rows, inventory_data=inventory)
        self.assertFalse(rep_complex.ok)
        self.assertTrue(any("invalid calendar date '2026-02-30'" in e for e in rep_complex.errors))
        self.assertIn("https://err.ee/source-1?fbclid=xyz999", rep_complex.duplicate_urls)
        self.assertEqual(len(rep_complex.prohibited_urls), 1)
        self.assertEqual(len(rep_complex.unknown_inventory_urls), 1)
        self.assertTrue(any("contradicts inaccessible Access_Status" in e for e in rep_complex.errors))
        self.assertTrue(any("unverified GDELT seen date" in e for e in rep_complex.errors))
        self.assertTrue(any("uninspected Stage 1 record" in e for e in rep_complex.errors))

        # 3) Corrupt UTF-8 file rejected cleanly
        bad_bytes_csv = self.tmp_dir / "bad_encoding.csv"
        bad_bytes_csv.write_bytes(b"Title,Publisher\n\xff\xfeInvalid")
        rep_enc = validate_csv_file(bad_bytes_csv)
        self.assertFalse(rep_enc.ok)
        self.assertTrue(any("Invalid UTF-8 encoding" in e for e in rep_enc.errors))

    def test_formula_injection_detection_sanitization_and_stage1_verified_refusal(self) -> None:
        settings = load_settings(AUTOMATION_DIR)
        inventory = {"candidates": [{"candidate_id": "C001", "url": "https://err.ee/safe-1"}]}

        # Unsanitized formula cells MUST fail validation
        evil_row = _sample_csv_row(
            Title="=CMD|' /C calc'!A0",
            Publisher=" +SUM(1,2)",
            Content_Summary="@IMPORTXML('http://evil.invalid')",
            URL="https://err.ee/safe-1",
        )
        rep_evil = validate_csv_rows(
            [list(EXPECTED_CSV_COLUMNS), [evil_row[c] for c in EXPECTED_CSV_COLUMNS]],
            inventory_data=inventory,
        )
        self.assertFalse(rep_evil.ok)
        self.assertEqual(len(rep_evil.formula_injection_cells), 3)

        # Stage 1 preliminary record attempting Verified MUST be refused by export_reconciled_csv
        prelim_stage1 = _sample_csv_row(
            URL="https://err.ee/safe-1",
            Verification_Status="Verified",
            factual_claim_verification_status="Pending Antigravity primary inspection",
        )
        with self.assertRaises(ValueError):
            export_reconciled_csv(
                [prelim_stage1],
                output_dir=self.tmp_dir,
                run_date="2026-11-28",
                tz=settings.tz,
                inventory_data=inventory,
            )

        # Safe reconciled export sanitizes formulas cleanly, writes UTF-8 BOM + rerun-safe paths atomically
        reconciled = _sample_csv_row(
            Title="=CMD|' /C calc'!A0",
            URL="https://err.ee/safe-1",
            Verification_Status="Verified",
            reconciled_verified=True,
            reconciliation_evidence={
                "verified_by": "analyst_qa",
                "verified_at": "2026-11-28T10:00:00+03:00",
                "evidence_ref": "manual_primary_check_C001",
            },
        )
        out1, rep1 = export_reconciled_csv(
            [reconciled],
            output_dir=self.tmp_dir,
            run_date="2026-11-28",
            tz=settings.tz,
            inventory_data=inventory,
            include_utf8_bom=True,
        )
        out2, _rep2 = export_reconciled_csv(
            [reconciled],
            output_dir=self.tmp_dir,
            run_date="2026-11-28",
            tz=settings.tz,
            inventory_data=inventory,
            include_utf8_bom=True,
        )
        self.assertTrue(rep1.ok)
        self.assertTrue(rep1.has_utf8_bom)
        self.assertTrue(rep1.windows_excel_compatible)
        self.assertNotEqual(out1, out2)
        self.assertIn("_rerun_", out2.name)
        self.assertEqual(sanitize_csv_cell("-1+1"), "'-1+1")
        parsed_back = list(csv.reader(io.StringIO(out1.read_text(encoding="utf-8-sig"), newline="")))
        self.assertEqual(parsed_back[1][0], "'=CMD|' /C calc'!A0")

    def test_cross_format_integrity_checker_detects_mismatches(self) -> None:
        chk = self.tmp_dir / "chk.json"
        s_json = self.tmp_dir / "structured.json"
        a_json = self.tmp_dir / "audit.json"
        md_file = self.tmp_dir / "report.md"
        csv_file = self.tmp_dir / "final.csv"

        chk.write_text(
            json.dumps({
                "run_date": "2026-11-28",
                "research_window": {"start": "2026-11-22", "end": "2026-11-28"},
                "coverage_gaps": [{"category": "Russia", "status": "error_timeout"}],
                "candidates": [{"candidate_id": "C001", "url": "https://err.ee/source-1"}],
            }),
            encoding="utf-8",
        )
        meta = {
            "provider": "gemini",
            "run_date": "2026-11-28",
            "start_date": "2026-11-22",
            "end_date": "2026-11-28",
            "requested_model": "gemini-3.1-flash-lite",
            "actual_model": "gemini-3.1-flash-lite",
            "estimated_cost_usd": None,
            "cost_status": "unknown_pricing",
            "token_usage_known": True,
            "coverage_gaps": [{"category": "Russia", "status": "error_timeout"}],
        }
        accounting = {
            "total_input_candidates": 1,
            "validated_count": 1,
            "rejected_or_incomplete_count": 0,
            "unprocessed_count": 0,
            "accounted_total": 1,
            "accounting_check_passed": True,
        }
        s_json.write_text(
            json.dumps({
                "meta": meta,
                "accounting": accounting,
                "validated_records": [{"candidate_id": "C001", "original_url": "https://err.ee/source-1"}],
                "rejected_or_incomplete_records": [],
                "unprocessed_records": [],
            }),
            encoding="utf-8",
        )
        a_json.write_text(json.dumps({"meta": meta, "accounting": accounting}), encoding="utf-8")
        md_file.write_text("# Report 2026-11-28\n- https://err.ee/source-1\n", encoding="utf-8")

        buf = io.StringIO(newline="")
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(list(EXPECTED_CSV_COLUMNS))
        row = _sample_csv_row(URL="https://err.ee/source-1")
        w.writerow([row[c] for c in EXPECTED_CSV_COLUMNS])
        csv_file.write_text(buf.getvalue(), encoding="utf-8")

        rc_ok = voc.main([
            "--csv", str(csv_file),
            "--inventory-json", str(chk),
            "--structured-json", str(s_json),
            "--audit-json", str(a_json),
            "--markdown", str(md_file),
        ])
        self.assertEqual(rc_ok, 0)

        # Introduce unknown-pricing $0.0 violation and drop validated URL from Markdown -> must fail (rc=1)
        bad_meta = {**meta, "estimated_cost_usd": 0.0}
        s_json.write_text(
            json.dumps({
                "meta": bad_meta,
                "accounting": accounting,
                "validated_records": [{"candidate_id": "C001", "original_url": "https://err.ee/source-1"}],
                "rejected_or_incomplete_records": [],
                "unprocessed_records": [],
            }),
            encoding="utf-8",
        )
        md_file.write_text("# Report 2026-11-28\nNo URL here\n", encoding="utf-8")
        cross_bad = verify_cross_format_integrity(
            structured_json_path=s_json,
            audit_json_path=a_json,
            markdown_path=md_file,
            checkpoint_json_path=chk,
            csv_path=csv_file,
        )
        self.assertFalse(cross_bad.ok)
        self.assertTrue(any("reported as $0.0" in e for e in cross_bad.errors))
        self.assertTrue(any("missing validated URL" in e for e in cross_bad.errors))
        self.assertEqual(
            voc.main(["--csv", str(csv_file), "--structured-json", str(s_json), "--audit-json", str(a_json)]),
            1,
        )
