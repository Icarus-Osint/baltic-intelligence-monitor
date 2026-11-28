"""End-to-end offline integration tests covering collection -> analysis -> validation -> export -> CSV QA."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from unittest import mock

import collect_osint_sources as cos
import run_gemini_research as rg
import run_mistral_research as rm
import validate_osint_csv as voc
from osint_agent.config import load_settings
from osint_agent.config_loader import ConfigValidationError
from osint_agent.export import (
    EXPECTED_CSV_COLUMNS,
    export_reconciled_csv,
    verify_cross_format_integrity,
)
from osint_agent.http_client import build_llm_http_policy
from osint_agent.providers.gemini import GeminiProvider
from tests.helpers import AUTOMATION_DIR, DISCOVERY_PROMPT_MD, OfflineTestCase


def _build_full_structured_reply(candidate_ids_and_countries: list[tuple[str, str, str, str]]) -> str:
    records = []
    for cid, country, tier, access_ver in candidate_ids_and_countries:
        records.append({
            "candidate_id": cid,
            "normalized_title": "",
            "publisher": "Public Broadcaster",
            "event_date": "2026-11-27",
            "source_type": "News Article",
            "is_primary_official_document": False,
            "geographic_relevance": [country],
            "page_access_verification_status": access_ver,
            "content_summary": (
                f"Evidence summary for {cid}."
                if access_ver == "Partially verified"
                else "Sayfa içeriğine otomatik erişilemedi; yalnızca GDELT başlığı mevcuttur."
            ),
            "thesis_relevance_tier": tier,
            "thesis_relevance": f"Justification for {cid}.",
            "reliability_notes": "Pending Antigravity primary inspection.",
        })
    return json.dumps({
        "executive_summary": "Entegrasyon ozeti.",
        "official_document_gap_note": "Resmi belge bulunmamaktadir.",
        "records": records,
        "top_5_valuable_candidate_ids": [candidate_ids_and_countries[0][0]],
        "research_questions": ["Test soru 1?"],
        "verification_priorities": ["Test oncelik 1"],
    }, ensure_ascii=False)


class EndToEndOfflineIntegrationTests(OfflineTestCase):
    def test_end_to_end_collection_to_dual_providers_to_reconciled_csv_qa(self) -> None:
        base_cfg = load_settings(AUTOMATION_DIR)
        cfg = replace(
            base_cfg,
            log_dir=self.tmp_dir / "logs",
            gemini_inbox_dir=self.tmp_dir / "g_inbox",
            mistral_inbox_dir=self.tmp_dir / "m_inbox",
            prompt_file=DISCOVERY_PROMPT_MD,
            gdelt_request_interval_sec=0.0,
            gdelt_max_retry_after_sec=30.0,
            gdelt_max_retries=0,
            max_unique_candidates=2,  # Forces 1 overflow candidate into overflow_candidates
            max_pages_to_inspect=2,
        )
        cfg.gemini_inbox_dir.mkdir(parents=True, exist_ok=True)
        cfg.mistral_inbox_dir.mkdir(parents=True, exist_ok=True)

        # Step 1: Collection-only with duplicates, overflow, empty 200 category, and long Retry-After endpoint deferral
        searches = (
            ("Estonia", "q_ee"),
            ("Latvia", "q_lv"),
            ("De-Russification", "q_dr"),
            ("Russia", "q_ru"),
            ("Ukraine", "q_ua"),
        )
        cfg_file_dir = self.tmp_dir / "cfg"
        cfg_file_dir.mkdir()
        (cfg_file_dir / "queries.json").write_text(
            json.dumps({"schema_version": "1.0", "gdelt_searches": [{"category": c, "query": q} for c, q in searches]}),
            encoding="utf-8",
        )
        for name in ("guardrails.json", "pricing.json"):
            (cfg_file_dir / name).write_text((AUTOMATION_DIR / "config" / name).read_text(encoding="utf-8"), encoding="utf-8")
        cfg = replace(cfg, config_dir=cfg_file_dir)

        ee_payload = json.dumps({
            "articles": [
                {
                    "title": "Estonia Russian minority school transition bill",
                    "url": "https://err.ee/e2e-1?utm_source=feed",
                    "domain": "err.ee",
                    "language": "English",
                    "sourcecountry": "Estonia",
                    "seendate": "20261127T080000Z",
                },
                {
                    "title": "Estonia Russian minority school transition bill",
                    "url": "https://err.ee/e2e-1?fbclid=dup99",  # Normalized duplicate -> logged
                    "domain": "err.ee",
                    "language": "Estonian",
                    "sourcecountry": "Estonia",
                    "seendate": "20261127T080500Z",
                },
            ]
        })
        lv_payload = json.dumps({"articles": []})
        dr_payload = json.dumps({
            "articles": [
                {
                    "title": "Latvia transitions minority schools language policy",
                    "url": "https://lsm.lv/e2e-2",
                    "domain": "lsm.lv",
                    "language": "English",
                    "sourcecountry": "Latvia",
                    "seendate": "20261127T090000Z",
                },
                {
                    "title": "Vilnius Polish TV overview (overflow item)",
                    "url": "https://kurierwilenski.lt/e2e-overflow",
                    "domain": "kurierwilenski.lt",
                    "language": "Polish",
                    "sourcecountry": "Lithuania",
                    "seendate": "20261127T100000Z",
                },
            ]
        })

        def fake_http(_self, method=None, url="", params=None, **_kwargs):
            if "api.gdeltproject.org" in url:
                q = (params or {}).get("query", "")
                if q == "q_ee":
                    return mock.Mock(status_code=200, url=url, headers={"Content-Type": "application/json"}, text=ee_payload, content=ee_payload.encode())
                if q == "q_lv":
                    return mock.Mock(status_code=200, url=url, headers={"Content-Type": "application/json"}, text=lv_payload, content=lv_payload.encode())
                if q == "q_dr":
                    return mock.Mock(status_code=200, url=url, headers={"Content-Type": "application/json"}, text=dr_payload, content=dr_payload.encode())
                # Russia triggers Retry-After: 120 -> Ukraine MUST defer with 0 additional HTTP calls!
                return mock.Mock(status_code=429, url=url, headers={"Retry-After": "120"}, text="429", content=b"429")
            # Page HTML inspection for ERR and LSM
            html = "<html><head><title>School Law</title><meta property='article:published_time' content='2026-11-27T07:00:00Z'></head><body><article>Estonia Latvia Russian minority schools state language transition reform.</article></body></html>"
            return mock.Mock(status_code=200, url=url, headers={"Content-Type": "text/html"}, text=html, content=html.encode())

        with mock.patch("requests.Session.request", autospec=True, side_effect=fake_http), \
             mock.patch("time.sleep"), \
             mock.patch.object(cos, "load_settings", return_value=cfg), \
             mock.patch.object(sys, "argv", ["collect_osint_sources.py", "--output-dir", str(cfg.gemini_inbox_dir)]):
            rc_collect = cos.main()
        self.assertEqual(rc_collect, 0)
        checkpoints = list(cfg.gemini_inbox_dir.glob("gdelt_candidates_*.json"))
        self.assertEqual(len(checkpoints), 1)
        chk_path = checkpoints[0]
        chk_data = json.loads(chk_path.read_text(encoding="utf-8"))
        self.assertEqual(chk_data["execution_mode"], "collection_only")
        self.assertEqual([c["candidate_id"] for c in chk_data["candidates"]], ["C001", "C002"])
        self.assertEqual(len(chk_data["duplicate_candidates"]), 1)
        self.assertEqual(len(chk_data["overflow_candidates"]), 1)
        self.assertEqual([g["category"] for g in chk_data["coverage_gaps"]], ["Russia", "Ukraine"])

        # Step 2: Same checkpoint -> Mistral --structured & Gemini --structured
        reply_text = _build_full_structured_reply([
            ("C001", "Estonia", "Direct", "Partially verified"),
            ("C002", "Latvia", "Direct", "Partially verified"),
        ])
        m_api_body = json.dumps({
            "model": "mistral-small-latest",
            "choices": [{"finish_reason": "stop", "message": {"content": reply_text}}],
            "usage": {"prompt_tokens": 600, "completion_tokens": 350, "total_tokens": 950},
        })
        m_resp = mock.Mock(status_code=200, url=rm.MISTRAL_ENDPOINT, headers={"Content-Type": "application/json"}, text=m_api_body, content=m_api_body.encode())

        with mock.patch.object(rm, "CONFIG_DIR", cfg_file_dir), \
             mock.patch.object(rm, "MISTRAL_INBOX_DIR", cfg.mistral_inbox_dir), \
             mock.patch.object(rm, "LOG_DIR", cfg.log_dir), \
             mock.patch.object(rm, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.object(rm, "load_dotenv"), \
             mock.patch.dict(os.environ, {"MISTRAL_API_KEY": "FAKE_MISTRAL_E2E"}, clear=False), \
             mock.patch("requests.Session.request", return_value=m_resp), \
             mock.patch.object(sys, "argv", ["run_mistral_research.py", "--input-json", str(chk_path), "--structured"]):
            rc_m = rm.main()
        self.assertEqual(rc_m, 0)

        fake_client = mock.Mock()
        fake_client.models.generate_content.return_value = mock.Mock(
            text=reply_text,
            candidates=[mock.Mock(finish_reason="STOP")],
            usage_metadata=mock.Mock(prompt_token_count=600, candidates_token_count=350, total_token_count=950),
        )
        with mock.patch.object(rg, "CONFIG_DIR", cfg_file_dir), \
             mock.patch.object(rg, "INBOX_DIR", cfg.gemini_inbox_dir), \
             mock.patch.object(rg, "LOG_DIR", cfg.log_dir), \
             mock.patch.object(rg, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.object(rg, "load_dotenv"), \
             mock.patch.dict(os.environ, {"GEMINI_API_KEY": "FAKE_GEMINI_E2E"}, clear=False), \
             mock.patch.object(rg.genai, "Client", return_value=fake_client):
            rc_g = rg.main(["--input-json", str(chk_path), "--model", "gemini-unpriced-test-model", "--structured", "--allow-unknown-pricing"])
        self.assertEqual(rc_g, 0)

        m_struct = [p for p in cfg.mistral_inbox_dir.glob("*_structured_*.json")][0]
        m_audit = [p for p in cfg.mistral_inbox_dir.glob("*_audit_*.json")][0]
        m_md = [p for p in cfg.mistral_inbox_dir.glob("*_raw_*.md")][0]
        g_struct = [p for p in cfg.gemini_inbox_dir.glob("gemini_*_structured_*.json")][0]
        g_audit = [p for p in cfg.gemini_inbox_dir.glob("gemini_*_audit_*.json")][0]
        g_md = [p for p in cfg.gemini_inbox_dir.glob("gemini_*_raw_*.md")][0]

        g_data = json.loads(g_struct.read_text(encoding="utf-8"))
        self.assertIsNone(g_data["meta"]["estimated_cost_usd"])
        self.assertEqual(g_data["meta"]["cost_status"], "unknown_pricing")
        self.assertIn("does NOT guarantee free-tier usage", g_data["meta"]["unknown_pricing_disclaimer"])

        # Step 3: Post-reconciliation final 15-column CSV export & cross-format QA check!
        m_data = json.loads(m_struct.read_text(encoding="utf-8"))
        csv_rows_input = []
        for rec in m_data["validated_records"]:
            csv_rows_input.append({
                "Title": rec["original_title"],
                "Publisher": rec["publisher"],
                "Country_or_Institution": rec["publisher_country"],
                "Publication_Date": "2026-11-27",
                "Event_Date": rec["event_date"],
                "URL": rec["original_url"],
                "Source_Type": "Secondary",
                "Content_Summary": rec["content_summary"],
                "Research_Relevance": "Estonia/Latvia education reform monitoring.",
                "Thesis_Relevance": rec["thesis_relevance"],
                "Reliability_Notes": "Primary source opened and cross-checked.",
                "Geographic_Category": rec["publisher_country"],
                "Research_Theme": "De-Russification",
                "Verification_Status": "Verified",
                "Access_Status": "Open",
                "reconciled_verified": True,
                "reconciliation_evidence": {
                    "verified_by": "analyst_qa",
                    "verified_at": "2026-11-27T18:00:00+03:00",
                    "evidence_ref": f"manual_primary_check_{rec['candidate_id']}",
                },
            })

        csv_dir = self.tmp_dir / "01_Sources"
        csv_path, _csv_rep = export_reconciled_csv(
            csv_rows_input,
            output_dir=csv_dir,
            run_date="2026-11-27",
            tz=cfg.tz,
            inventory_data=chk_data,
        )

        self.assertEqual(
            voc.main([
                "--csv", str(csv_path),
                "--inventory-json", str(chk_path),
                "--structured-json", str(m_struct),
                "--audit-json", str(m_audit),
                "--markdown", str(m_md),
            ]),
            0,
        )
        cross_g = verify_cross_format_integrity(
            structured_json_path=g_struct,
            audit_json_path=g_audit,
            markdown_path=g_md,
            checkpoint_json_path=chk_path,
            csv_path=csv_path,
        )
        self.assertTrue(cross_g.ok, cross_g.errors)

    def test_invalid_config_and_forced_retry_settings_rejected_before_any_call(self) -> None:
        bad_cfg_dir = self.tmp_dir / "bad_cfg"
        bad_cfg_dir.mkdir()
        (bad_cfg_dir / "queries.json").write_text('{"gdelt_searches": []}', encoding="utf-8")
        (bad_cfg_dir / "guardrails.json").write_text("{}", encoding="utf-8")
        (bad_cfg_dir / "pricing.json").write_text("{}", encoding="utf-8")

        with mock.patch.object(sys, "argv", ["collect_osint_sources.py", "--config-dir", str(bad_cfg_dir)]), \
             mock.patch("requests.Session.request", side_effect=AssertionError("Must not call HTTP on invalid config")):
            rc = cos.main()
        self.assertEqual(rc, 2)

        # Retry policy cannot be enabled even via tampered ProjectSettings
        settings = load_settings(AUTOMATION_DIR)
        with self.assertRaises(ValueError):
            build_llm_http_policy(replace(settings, mistral_max_retries=2))
        gp_tampered = GeminiProvider(api_key="FAKE", settings=replace(settings, gemini_max_retries=1), allow_env_lookup=False)
        with self.assertRaises(ValueError):
            gp_tampered._build_http_options(None)

    def test_core_only_profile_and_windows_wrapper_files_compatible(self) -> None:
        # Simulate core-only environment (no google-genai installed): collection, Mistral & CSV QA CLI work!
        code = "\n".join([
            "import sys",
            f"sys.path.insert(0, {repr(str(AUTOMATION_DIR))})",
            "sys.modules['google'] = None",
            "sys.modules['google.genai'] = None",
            "import collect_osint_sources, run_mistral_research, validate_osint_csv",
            "print('CORE_PROFILE_OK')",
        ])
        proc = subprocess.run(
            [sys.executable, "-B", "-c", code],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

        # Verify dependency separation files & Windows batch entry points reference existing scripts
        setup_txt = (AUTOMATION_DIR / "setup.bat").read_text(encoding="utf-8")
        run_txt = (AUTOMATION_DIR / "run_now.bat").read_text(encoding="utf-8")
        req_core = (AUTOMATION_DIR / "requirements-core.txt").read_text(encoding="utf-8")
        req_gem = (AUTOMATION_DIR / "requirements-gemini.txt").read_text(encoding="utf-8")
        req_default = (AUTOMATION_DIR / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn("requirements.txt", setup_txt)
        self.assertIn("run_mistral_research.py", run_txt)
        self.assertNotIn("run_gemini_research.py", run_txt)
        self.assertNotIn("google-genai", req_core)
        self.assertIn("google-genai", req_gem)
        self.assertIn("requirements-gemini.txt", req_default)
