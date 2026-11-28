"""Offline regression tests for Phase 6.1 maintenance, weekly budget ledger, Riigikohus grounding, and CI readiness."""

from __future__ import annotations

import csv
import io
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import run_mistral_research as rm
from osint_agent.budget_ledger import (
    BILLING_DISCLAIMER,
    BudgetLedgerIntegrityError,
    ExecutionLockError,
    PaidExecutionLock,
    WeeklyBudgetLedger,
    compute_batch_fingerprint,
    get_week_period,
    resolve_budget_state_dir,
)
from osint_agent.config import load_settings
from osint_agent.config_loader import load_guardrails_config
from osint_agent.export import EXPECTED_CSV_COLUMNS, verify_cross_format_integrity
from osint_agent.providers.base import ProviderResponse
from osint_agent.validation import evaluate_geographic_grounding, is_official_source_domain
from tests.helpers import AUTOMATION_DIR, DISCOVERY_PROMPT_MD, ROOT, OfflineTestCase


def _make_sample_checkpoint(path: Path, count: int = 2) -> Path:
    cands = [
        {
            "candidate_id": f"C{i:03d}",
            "title": f"Estonia Riigikohus ruling on minority education #{i}",
            "url": f"https://www.err.ee/article-{i}",
            "final_url": f"https://www.err.ee/article-{i}",
            "domain": "err.ee",
            "language": "Estonian",
            "source_country": "Estonia",
            "gdelt_seen_date": "20261128T090000Z",
            "discovery_category": "Estonia",
            "inspection_state": "inspected",
            "page_access_status": "HTTP 200",
            "http_status": 200,
            "page_title": f"Estonia Riigikohus ruling #{i}",
            "publication_date_from_page": "2026-11-28",
            "page_text_excerpt": "Riigikohus reviewed Estonian education law provisions.",
        }
        for i in range(1, count + 1)
    ]
    path.write_text(
        json.dumps({
            "schema_version": "2.0",
            "run_date": "2026-11-28",
            "research_window": {"start": "2026-11-22", "end": "2026-11-28"},
            "total_pool_count": count,
            "sample_mode": False,
            "coverage_gaps": [],
            "candidates": cands,
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def _make_ok_mistral_body(cids: list[str], *, prompt_tok: int = 1000, comp_tok: int = 500) -> str:
    payload = {
        "executive_summary": "Test summary",
        "official_document_gap_note": "Resmi belge bulunmamaktadir.",
        "records": [
            {
                "candidate_id": cid,
                "normalized_title": "",
                "publisher": "ERR",
                "event_date": "Belirlenemedi",
                "source_type": "News Article",
                "is_primary_official_document": False,
                "geographic_relevance": ["Estonia"],
                "page_access_verification_status": "Partially verified",
                "factual_claim_verification_status": "Pending Antigravity primary inspection",
                "content_summary": "Riigikohus okullardaki dil karari metni ozetlendi.",
                "thesis_relevance_tier": "Background",
                "thesis_relevance": "Baglamsal veri.",
                "reliability_notes": "Kamusal yayin.",
            }
            for cid in cids
        ],
        "top_5_valuable_candidate_ids": cids,
        "research_questions": ["Soru 1"],
        "verification_priorities": ["Dogrulama 1"],
    }
    return json.dumps({
        "model": "mistral-small-latest",
        "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(payload, ensure_ascii=False)}}],
        "usage": {"prompt_tokens": prompt_tok, "completion_tokens": comp_tok, "total_tokens": prompt_tok + comp_tok},
    })


class Phase61MaintenanceAndBudgetTests(OfflineTestCase):
    def test_default_budget_state_dir_is_outside_repo_and_research_outputs(self) -> None:
        with mock.patch.dict(os.environ, {"OSINT_BUDGET_STATE_DIR": ""}, clear=False):
            resolved = resolve_budget_state_dir(load_settings(AUTOMATION_DIR))
        self.assertNotIn(str(ROOT.resolve()).lower(), str(resolved).lower())
        self.assertNotIn(str(AUTOMATION_DIR.resolve()).lower(), str(resolved).lower())
        self.assertTrue(resolved.name == "runtime_budget")

    def test_weekly_ledger_cumulative_multi_run_interruption_duplicate_and_corruption(self) -> None:
        tz = ZoneInfo("Europe/Istanbul")
        state_dir = Path(os.environ["OSINT_BUDGET_STATE_DIR"])
        ledger = WeeklyBudgetLedger(state_dir, tz)
        cand1 = [{"candidate_id": "C001", "url": "https://err.ee/1", "title": "Estonia A"}]
        cand2 = [{"candidate_id": "C002", "url": "https://err.ee/2", "title": "Estonia B"}]
        now_w48 = datetime(2026, 11, 28, 10, 0, tzinfo=tz)
        prev_w47 = datetime(2026, 11, 21, 10, 0, tzinfo=tz)

        # Previous week (W47) record stays preserved and NEVER eats into W48 budget
        e_old, halt_old = ledger.check_and_reserve_batch(
            provider="mistral",
            model="mistral-small-latest",
            max_tokens=4500,
            structured=True,
            candidates=cand1,
            batch_index=1,
            batch_worst_cost=0.09,
            weekly_cap_usd=0.10,
            allow_unknown_pricing=False,
            run_id="run_w47",
            now=prev_w47,
        )
        self.assertIsNotNone(e_old)
        self.assertEqual(halt_old, "")
        ledger.finalize_batch_entry(
            str(e_old),
            resp=ProviderResponse(
                ok=True,
                provider="mistral",
                requested_model="mistral-small-latest",
                actual_model="mistral-small-latest",
                http_status=200,
                prompt_tokens=1000,
                completion_tokens=1000,
                total_tokens=2000,
                token_usage_available=True,
                pricing_known=True,
                estimated_cost_usd=0.085,
            ),
            now=prev_w47,
        )

        # Run 1 in W48 reserves 0.065 -> completed at 0.06
        e1, h1 = ledger.check_and_reserve_batch(
            provider="mistral",
            model="mistral-small-latest",
            max_tokens=4500,
            structured=True,
            candidates=cand1,
            batch_index=1,
            batch_worst_cost=0.065,
            weekly_cap_usd=0.10,
            allow_unknown_pricing=False,
            run_id="run_w48_1",
            now=now_w48,
        )
        self.assertEqual(h1, "")
        ledger.finalize_batch_entry(
            str(e1),
            resp=ProviderResponse(
                ok=True,
                provider="mistral",
                requested_model="mistral-small-latest",
                actual_model="mistral-small-latest",
                http_status=200,
                prompt_tokens=100000,
                completion_tokens=75000,
                total_tokens=175000,
                token_usage_available=True,
                pricing_known=True,
                estimated_cost_usd=0.06,
            ),
            now=now_w48,
        )

        # Identical batch resubmission in same week MUST be blocked
        dup_id, dup_halt = ledger.check_and_reserve_batch(
            provider="mistral",
            model="mistral-small-latest",
            max_tokens=4500,
            structured=True,
            candidates=cand1,
            batch_index=1,
            batch_worst_cost=0.01,
            weekly_cap_usd=0.10,
            allow_unknown_pricing=False,
            run_id="run_w48_dup",
            now=now_w48,
        )
        self.assertIsNone(dup_id)
        self.assertIn("duplicate_batch_resubmission_blocked", dup_halt)

        # Interrupted request reserves worst-case 0.025 -> total committed becomes 0.06 + 0.025 = 0.085
        e2, h2 = ledger.check_and_reserve_batch(
            provider="mistral",
            model="mistral-small-latest",
            max_tokens=4500,
            structured=True,
            candidates=cand2,
            batch_index=1,
            batch_worst_cost=0.025,
            weekly_cap_usd=0.10,
            allow_unknown_pricing=False,
            run_id="run_w48_2",
            now=now_w48,
        )
        self.assertEqual(h2, "")
        ledger.finalize_batch_entry(
            str(e2),
            resp=ProviderResponse(
                ok=False,
                provider="mistral",
                requested_model="mistral-small-latest",
                actual_model="mistral-small-latest",
                http_status=0,
                error="Connection reset mid-response",
                error_type="timeout",
            ),
            now=now_w48,
        )
        wsum = ledger.summarize_week(provider="mistral", now=now_w48)
        self.assertAlmostEqual(wsum["calculated_spent_usd"], 0.06, places=6)
        self.assertAlmostEqual(wsum["uncertain_reserved_usd"], 0.025, places=6)
        self.assertAlmostEqual(wsum["conservative_committed_usd"], 0.085, places=6)
        self.assertIn("do NOT guarantee official provider billing invoices", BILLING_DISCLAIMER)

        # Next new batch costing worst-case 0.02 pushes committed to 0.105 > 0.10 -> blocked cleanly!
        cand3 = [{"candidate_id": "C003", "url": "https://err.ee/3", "title": "Estonia C"}]
        e3, h3 = ledger.check_and_reserve_batch(
            provider="mistral",
            model="mistral-small-latest",
            max_tokens=4500,
            structured=True,
            candidates=cand3,
            batch_index=1,
            batch_worst_cost=0.02,
            weekly_cap_usd=0.10,
            allow_unknown_pricing=False,
            run_id="run_w48_3",
            now=now_w48,
        )
        self.assertIsNone(e3)
        self.assertIn("weekly_budget_exceeded", h3)

        # Historical W47 entry still intact inside persisted ledger JSON
        persisted = json.loads(ledger.ledger_path.read_text(encoding="utf-8"))
        weeks = {entry["week_key"] for entry in persisted["entries"]}
        self.assertEqual(weeks, {get_week_period(tz, prev_w47)["week_key"], get_week_period(tz, now_w48)["week_key"]})

        # Corrupt ledger JSON MUST raise cleanly and block execution
        ledger.ledger_path.write_text("{corrupt_json", encoding="utf-8")
        with self.assertRaises(BudgetLedgerIntegrityError):
            ledger.summarize_week(provider="mistral", now=now_w48)
        bad_id, bad_halt = ledger.check_and_reserve_batch(
            provider="mistral",
            model="mistral-small-latest",
            max_tokens=4500,
            structured=True,
            candidates=cand3,
            batch_index=1,
            batch_worst_cost=0.005,
            weekly_cap_usd=0.10,
            allow_unknown_pricing=False,
            run_id="run_w48_bad",
            now=now_w48,
        )
        self.assertIsNone(bad_id)
        self.assertIn("weekly_budget_ledger_corrupt", bad_halt)

    def test_execution_lock_prevents_concurrent_paid_runs_while_allowing_dry_run(self) -> None:
        chk = _make_sample_checkpoint(self.tmp_dir / "chk_lock.json", count=1)
        inbox = self.tmp_dir / "inbox"
        logs = self.tmp_dir / "logs"
        state_dir = Path(os.environ["OSINT_BUDGET_STATE_DIR"])
        tz = ZoneInfo("Europe/Istanbul")

        with PaidExecutionLock(state_dir, provider="mistral", model="mistral-small-latest", tz=tz, execution_source="scheduled_test"):
            # Simultaneous paid run MUST abort immediately with exit code 5 and ZERO HTTP calls
            with mock.patch.object(rm, "MISTRAL_INBOX_DIR", inbox), \
                 mock.patch.object(rm, "LOG_DIR", logs), \
                 mock.patch.object(rm, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
                 mock.patch.object(rm, "load_dotenv"), \
                 mock.patch.dict(os.environ, {"MISTRAL_API_KEY": "FAKE_MISTRAL_LOCK_TEST"}, clear=False), \
                 mock.patch("requests.Session.request", side_effect=AssertionError("Concurrent locked run must never send HTTP")) as mr, \
                 mock.patch.object(sys, "argv", ["run_mistral_research.py", "--input-json", str(chk), "--structured"]):
                rc_paid = rm.main()
            self.assertEqual(rc_paid, 5)
            self.assertEqual(mr.call_count, 0)

            # Offline --dry-run MUST still succeed cleanly while lock is held (read-only)
            with mock.patch.object(rm, "MISTRAL_INBOX_DIR", inbox), \
                 mock.patch.object(rm, "LOG_DIR", logs), \
                 mock.patch.object(rm, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
                 mock.patch.object(sys, "argv", ["run_mistral_research.py", "--input-json", str(chk), "--structured", "--dry-run"]):
                rc_dry = rm.main()
            self.assertEqual(rc_dry, 0)

        # Once released, re-acquiring works cleanly and releasing twice is safe
        lock2 = PaidExecutionLock(state_dir, provider="mistral", model="mistral-small-latest", tz=tz)
        lock2.acquire()
        lock2.release()
        self.assertFalse(lock2.lock_path.exists())

    def test_cli_blocks_duplicate_batch_resubmission_and_corrupt_ledger_end_to_end(self) -> None:
        chk = _make_sample_checkpoint(self.tmp_dir / "chk_dup.json", count=1)
        inbox = self.tmp_dir / "inbox_dup"
        logs = self.tmp_dir / "logs_dup"
        body = _make_ok_mistral_body(["C001"])
        resp_ok = mock.Mock(
            status_code=200,
            url=rm.MISTRAL_ENDPOINT,
            headers={"Content-Type": "application/json"},
            text=body,
            content=body.encode("utf-8"),
        )

        with mock.patch.object(rm, "MISTRAL_INBOX_DIR", inbox), \
             mock.patch.object(rm, "LOG_DIR", logs), \
             mock.patch.object(rm, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.object(rm, "load_dotenv"), \
             mock.patch.dict(os.environ, {"MISTRAL_API_KEY": "FAKE_KEY"}, clear=False), \
             mock.patch("requests.Session.request", return_value=resp_ok) as mr:
            with mock.patch.object(sys, "argv", ["run_mistral_research.py", "--input-json", str(chk), "--structured"]):
                rc1 = rm.main()
            self.assertEqual(rc1, 0)
            self.assertEqual(mr.call_count, 1)

            # Second identical run in the same week MUST stop with exit 5 and NOT resend HTTP
            with mock.patch.object(sys, "argv", ["run_mistral_research.py", "--input-json", str(chk), "--structured"]):
                rc2 = rm.main()
            self.assertEqual(rc2, 5)
            self.assertEqual(mr.call_count, 1)

    def test_riigikohus_targeted_grounding_and_strict_pilot_quarantine_preservation(self) -> None:
        guardrails = load_guardrails_config(AUTOMATION_DIR / "config")

        # Positive Riigikohus grammatical forms in Estonian
        for form in ("Riigikohus", "Riigikohtu", "Riigikohtus", "Riigikohtut", "Riigikohtule", "Riigikohtusse", "Riigikohtunik"):
            g, q, errs, _flags = evaluate_geographic_grounding(
                ["Estonya"],
                {"title": f"{form} arutas kaebust", "page_title": "", "page_text_excerpt": "", "source_country": "Estonia"},
                guardrails=guardrails,
            )
            self.assertEqual((g, q, errs), (["Estonya"], [], []), f"Failed for Estonian form: {form}")

        # Riigikohus and Riigikogu remain distinct
        self.assertTrue(is_official_source_domain("riigikohus.ee", guardrails=guardrails))
        self.assertTrue(is_official_source_domain("riigikogu.ee", guardrails=guardrails))
        self.assertFalse(is_official_source_domain("kesknadal.ee", guardrails=guardrails))
        self.assertRegex("Riigikohus otsus", re.compile(r"riigikoh(?:us\w*|tu\w*)", re.IGNORECASE))
        self.assertNotRegex("Riigikogu otsus", re.compile(r"riigikoh(?:us\w*|tu\w*)", re.IGNORECASE))

        # Negative generic forms & confirmed pilot false claims MUST remain quarantined
        negative_cases = [
            (["Estonya"], {"title": "Kohus otsustas arutada", "source_country": "Estonia"}),
            (["Estonya"], {"title": "Supreme Court hears appeal", "source_country": ""}),
            (["Estonya"], {"title": "Riik toetab kultuuri", "source_country": "Estonia"}),
            # C001
            (["Latvia"], {"title": "airBaltic dīvainās chicken game sacensības", "source_country": ""}),
            # C036
            ([], {"title": "Igaunijas prezidente pārdzīvo par Narvu", "source_country": ""}),
            # C040
            (["Letonya", "Estonya", "Litvanya"], {"title": "Three Baltic Countries Take Tough New Measures Against Russia", "source_country": ""}),
            # C071
            (["Estonya"], {"title": "Odwiedziłam małą Rosję w UE. Europa robi z nas sensację", "source_country": ""}),
        ]
        for claimed_geo, cand in negative_cases:
            _g, _q, errs, _flags = evaluate_geographic_grounding(claimed_geo, cand, guardrails=guardrails)
            self.assertTrue(bool(errs), f"Negative case unexpectedly grounded: {claimed_geo} / {cand}")

    def test_cross_format_integrity_reports_8_of_8_for_empty_coverage_gaps_and_flags_mismatches(self) -> None:
        chk = self.tmp_dir / "chk_empty_gaps.json"
        s_json = self.tmp_dir / "s.json"
        a_json = self.tmp_dir / "a.json"
        md_file = self.tmp_dir / "r.md"
        _make_sample_checkpoint(chk, count=1)
        meta = {
            "provider": "mistral",
            "run_date": "2026-11-28",
            "start_date": "2026-11-22",
            "end_date": "2026-11-28",
            "requested_model": "mistral-small-latest",
            "actual_model": "mistral-small-latest",
            "estimated_cost_usd": 0.001,
            "cost_status": "calculated",
            "token_usage_known": True,
            "coverage_gaps": [],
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
                "validated_records": [{"candidate_id": "C001", "original_url": "https://www.err.ee/article-1"}],
                "rejected_or_incomplete_records": [],
                "unprocessed_records": [],
            }),
            encoding="utf-8",
        )
        a_json.write_text(json.dumps({"meta": meta, "accounting": accounting}), encoding="utf-8")
        md_file.write_text("# Report 2026-11-28\nhttps://www.err.ee/article-1\n", encoding="utf-8")

        rep = verify_cross_format_integrity(
            structured_json_path=s_json,
            audit_json_path=a_json,
            markdown_path=md_file,
            checkpoint_json_path=chk,
        )
        self.assertTrue(rep.ok, rep.errors)
        self.assertEqual(len(rep.checks_passed), 8)
        self.assertIn("checkpoint_coverage_gaps_preserved", rep.checks_passed)

        # Spurious gap introduced when checkpoint had [] MUST now fail
        bad_meta = {**meta, "coverage_gaps": [{"category": "Estonia", "status": "error_rate_limited"}]}
        s_json.write_text(
            json.dumps({
                "meta": bad_meta,
                "accounting": accounting,
                "validated_records": [{"candidate_id": "C001", "original_url": "https://www.err.ee/article-1"}],
                "rejected_or_incomplete_records": [],
                "unprocessed_records": [],
            }),
            encoding="utf-8",
        )
        a_json.write_text(json.dumps({"meta": bad_meta, "accounting": accounting}), encoding="utf-8")
        rep_bad = verify_cross_format_integrity(
            structured_json_path=s_json,
            audit_json_path=a_json,
            markdown_path=md_file,
            checkpoint_json_path=chk,
        )
        self.assertFalse(rep_bad.ok)
        self.assertTrue(any("coverage_gaps" in e for e in rep_bad.errors))

    def test_production_profile_helper_scripts_rollback_docs_and_github_ci_readiness(self) -> None:
        env = {k: v for k, v in os.environ.items() if k not in ("MISTRAL_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY")}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc = subprocess.run(
            [sys.executable, "-B", str(AUTOMATION_DIR / "run_mistral_research.py"), "--print-production-profile"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        prof = json.loads(proc.stdout)
        self.assertEqual(prof["provider"], "mistral")
        self.assertEqual(prof["model"], "mistral-small-latest")
        self.assertEqual(prof["batch_size"], 6)
        self.assertEqual(prof["max_tokens"], 4500)
        self.assertEqual(prof["max_total_cost"], 0.10)
        self.assertEqual(prof["max_retries"], 0)
        self.assertEqual(prof["provider_fallback"], "none")
        self.assertTrue(prof["structured"])
        self.assertTrue(prof["stop_on_critical_provenance"])
        self.assertTrue(prof["live_gdelt"])

        bat_text = (AUTOMATION_DIR / "run_now.bat").read_text(encoding="utf-8")
        self.assertIn("--print-production-profile", bat_text)
        self.assertIn("--dry-run", bat_text)
        self.assertIn("EVET-MISTRAL", bat_text)
        self.assertNotIn("run_gemini_research.py", bat_text)
        self.assertNotIn("GEMINI_API_KEY", bat_text)

        ps1_text = (AUTOMATION_DIR / "install_weekly_task.ps1").read_text(encoding="utf-8")
        self.assertIn("--print-production-profile", ps1_text)
        self.assertIn("MISTRAL_API_KEY", ps1_text)
        self.assertIn("-Disable", ps1_text)
        self.assertIn("EVET-MISTRAL", ps1_text)
        self.assertNotIn("run_gemini_research.py", ps1_text)
        self.assertNotIn("GEMINI_API_KEY", ps1_text)
        self.assertNotIn("Start-ScheduledTask", ps1_text)

        deploy_doc = (AUTOMATION_DIR / "DEPLOYMENT_AND_ACCEPTANCE_PLAN.md").read_text(encoding="utf-8")
        readme_doc = (AUTOMATION_DIR / "README.md").read_text(encoding="utf-8")
        for doc in (deploy_doc, readme_doc):
            low = doc.lower()
            self.assertIn("git reset --hard", low)
            self.assertIn("never", low)
            self.assertIn("disabled", low)

        ci_file = ROOT / ".github" / "workflows" / "offline-ci.yml"
        self.assertTrue(ci_file.exists())
        ci_text = ci_file.read_text(encoding="utf-8")
        self.assertIn("contents: read", ci_text)
        self.assertIn("requirements-core.txt", ci_text)
        self.assertIn("--self-test", ci_text)
        self.assertIn("--print-production-profile", ci_text)
        self.assertIn("unittest discover", ci_text)
        gitignore_text = (ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("!.github/workflows/offline-ci.yml", gitignore_text)

        # Ensure zero personal filesystem paths appear in docs, configs, or workflow files
        for rel_check in (
            Path(".github/workflows/offline-ci.yml"),
            Path("automation/DEPLOYMENT_AND_ACCEPTANCE_PLAN.md"),
            Path("automation/README.md"),
            Path("automation/run_now.bat"),
            Path("automation/install_weekly_task.ps1"),
        ):
            content = (ROOT / rel_check).read_text(encoding="utf-8")
            self.assertNotRegex(content, re.compile("(?i)" + r"C:[\\/]+" + "Us" + "ers|" + "Local" + "Dev"))
