"""Offline parity, malformed/incomplete safety, partial-batch failure, and CLI mode tests."""

from __future__ import annotations

import json
import os
import sys
from unittest import mock

import run_gemini_research as rg
from osint_agent.config import load_settings
from osint_agent.pipeline import execute_batched_structured_pipeline
from osint_agent.providers.gemini import GeminiProvider
from osint_agent.providers.mistral import MistralProvider
from tests.helpers import (
    AUTOMATION_DIR,
    DISCOVERY_PROMPT_MD,
    MISTRAL_SAMPLE_CANDS,
    MISTRAL_SAMPLE_STRUCTURED,
    OfflineTestCase,
)


def _sample_parity_candidates() -> list[dict]:
    return [
        {
            "candidate_id": "C001",
            "title": "Latvia transitions Russian minority schools to Latvian language",
            "url": "https://lsm.lv/en/parity-1",
            "final_url": "https://lsm.lv/en/parity-1",
            "domain": "lsm.lv",
            "language": "English",
            "source_country": "Latvia",
            "gdelt_seen_date": "20261127T090000Z",
            "discovery_category": "De-Russification",
            "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
            "page_title": "Latvia minority schools reform",
            "publisher_from_page": "LSM",
            "publication_date_from_page": "2026-11-27T08:00:00+02:00",
            "page_text_excerpt": "Saeima passed the state language transition for minority schools in Latvia.",
            "http_status": 200,
        },
        {
            "candidate_id": "C002",
            "title": "Vilnius Polish television initiative",
            "url": "https://kurierwilenski.lt/parity-2",
            "final_url": "https://kurierwilenski.lt/parity-2",
            "domain": "kurierwilenski.lt",
            "language": "Polish",
            "source_country": "Lithuania",
            "gdelt_seen_date": "20261127T100000Z",
            "discovery_category": "Lithuania",
            "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
            "page_title": "Vilnius media",
            "publisher_from_page": "Kurier Wilenski",
            "publication_date_from_page": "2026-11-27T10:00:00+00:00",
            "page_text_excerpt": "Polish minority TV project in Vilnius, Lithuania.",
            "http_status": 200,
        },
        {
            "candidate_id": "C003",
            "title": "Blocked Verified override attempt",
            "url": "https://444.hu/parity-3",
            "final_url": "https://444.hu/parity-3",
            "domain": "444.hu",
            "language": "Hungarian",
            "source_country": "Hungary",
            "gdelt_seen_date": "20261127T110000Z",
            "discovery_category": "Ukraine",
            "page_access_status": "HTTP 403; content not inspected",
            "page_text_excerpt": "",
            "http_status": 403,
        },
        {
            "candidate_id": "C004",
            "title": "Contradiction test",
            "url": "https://news.day.az/parity-4",
            "final_url": "https://news.day.az/parity-4",
            "domain": "news.day.az",
            "language": "Russian",
            "source_country": "Azerbaijan",
            "gdelt_seen_date": "20261127T120000Z",
            "discovery_category": "Ukraine",
            "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
            "page_title": "Black sea news",
            "publisher_from_page": "Day.Az",
            "publication_date_from_page": "2026-11-27T12:00:00+04:00",
            "page_text_excerpt": "Black Sea shipping notice.",
            "http_status": 200,
        },
    ]


def _equivalent_model_payload() -> dict:
    return {
        "executive_summary": "Ortaksafha ozeti",
        "official_document_gap_note": "Resmi belge yok",
        "top_5_valuable_candidate_ids": ["C001", "C002"],
        "research_questions": ["Q1?"],
        "verification_priorities": ["P1"],
        "records": [
            {
                "candidate_id": "C001",
                "normalized_title": "",
                "publisher": "LSM",
                "event_date": "2026-11-27",
                "source_type": "News Article",
                "is_primary_official_document": False,
                "geographic_relevance": ["Latvia"],
                "page_access_verification_status": "Partially verified",
                "content_summary": "Latvia minority school language law approved.",
                "thesis_relevance_tier": "Direct",
                "thesis_relevance": "Direct Latvia de-Russification evidence.",
                "reliability_notes": "Public broadcaster.",
            },
            {
                "candidate_id": "C002",
                "normalized_title": "",
                "publisher": "Kurier Wilenski",
                "event_date": "2026-11-27",
                "source_type": "News Article",
                "is_primary_official_document": False,
                "geographic_relevance": ["Lithuania"],
                "page_access_verification_status": "Partially verified",
                "content_summary": "Vilnius Polish TV launch.",
                "thesis_relevance_tier": "Direct",  # Must be downgraded to Indirect for BOTH providers!
                "thesis_relevance": "Minority media.",
                "reliability_notes": "Verify primary text.",
            },
            {
                "candidate_id": "C003",
                "normalized_title": "",
                "publisher": "444.hu",
                "event_date": "Belirlenemedi",
                "source_type": "News Article",
                "is_primary_official_document": False,
                "geographic_relevance": ["Hungary"],
                "page_access_verification_status": "Verified",  # Forbidden in Stage 1 -> rejected for BOTH!
                "content_summary": "Sayfa içeriğine otomatik erişilemedi.",
                "thesis_relevance_tier": "Background",
                "thesis_relevance": "Unrelated.",
                "reliability_notes": "HTTP 403.",
            },
            {
                "candidate_id": "C004",
                "normalized_title": "",
                "publisher": "Day.Az",
                "event_date": "2026-11-27",
                "source_type": "News Article",
                "is_primary_official_document": False,
                "geographic_relevance": ["Ukraine"],
                "page_access_verification_status": "Not verified",
                "content_summary": "Sayfa içeriğine otomatik erişilemedi; yalnızca GDELT başlığı mevcuttur",
                "thesis_relevance_tier": "Direct",  # Downgraded to Background + needs_review for BOTH!
                "thesis_relevance": "Background.",
                "reliability_notes": "Portal.",
            },
        ],
    }


class SharedValidationParityTests(OfflineTestCase):
    def test_gemini_and_mistral_produce_equivalent_validation_and_accounting(self) -> None:
        settings = load_settings(AUTOMATION_DIR)
        template = DISCOVERY_PROMPT_MD.read_text(encoding="utf-8")
        cands = _sample_parity_candidates()
        structured_text = json.dumps(_equivalent_model_payload(), ensure_ascii=False)

        # Run through MistralProvider
        m_body = json.dumps({
            "model": "mistral-small-latest",
            "choices": [{"finish_reason": "stop", "message": {"content": structured_text}}],
            "usage": {"prompt_tokens": 800, "completion_tokens": 500, "total_tokens": 1300},
        })
        with mock.patch(
            "requests.Session.request",
            return_value=mock.Mock(
                status_code=200,
                url=settings.mistral_endpoint,
                headers={"Content-Type": "application/json"},
                text=m_body,
                content=m_body.encode("utf-8"),
            ),
        ):
            mp = MistralProvider(api_key="FAKE_M", settings=settings, allow_env_lookup=False)
            cons_m, aud_m, rc_m = execute_batched_structured_pipeline(
                template=template,
                selected=cands,
                start_date="2026-11-21",
                end_date="2026-11-27",
                run_date="2026-11-27",
                model="mistral-small-latest",
                batch_size=6,
                max_tokens=4500,
                max_total_cost=0.10,
                batch_dir=self.tmp_dir / "b_mistral",
                provider=mp,
                mode_label="Parity-Mistral",
                input_label="in-memory",
                total_pool_count=len(cands),
                is_sample=True,
            )

        # Run through GeminiProvider
        fake_genai = mock.Mock()
        fake_client = mock.Mock()
        fake_client.models.generate_content.return_value = mock.Mock(
            text=structured_text,
            candidates=[mock.Mock(finish_reason="STOP")],
            usage_metadata=mock.Mock(prompt_token_count=800, candidates_token_count=500, total_token_count=1300),
        )
        fake_genai.Client.return_value = fake_client
        gp = GeminiProvider(api_key="FAKE_G", settings=settings, genai_module=fake_genai, allow_env_lookup=False)
        cons_g, aud_g, rc_g = execute_batched_structured_pipeline(
            template=template,
            selected=cands,
            start_date="2026-11-21",
            end_date="2026-11-27",
            run_date="2026-11-27",
            model="gemini-3.1-flash-lite",
            batch_size=6,
            max_tokens=4500,
            max_total_cost=0.10,
            batch_dir=self.tmp_dir / "b_gemini",
            provider=gp,
            mode_label="Parity-Gemini",
            input_label="in-memory",
            total_pool_count=len(cands),
            is_sample=True,
            allow_unknown_pricing=True,
        )

        self.assertEqual(rc_m, 0)
        self.assertEqual(rc_g, 0)
        self.assertEqual(cons_m["accounting"], cons_g["accounting"])
        self.assertEqual(cons_m["summary_counts"], cons_g["summary_counts"])
        self.assertEqual(cons_m["validated_records"], cons_g["validated_records"])
        self.assertEqual(cons_m["rejected_or_incomplete_records"], cons_g["rejected_or_incomplete_records"])
        self.assertEqual(cons_m["top_5_valuable_candidate_ids"], cons_g["top_5_valuable_candidate_ids"])
        self.assertEqual(aud_m["total_hard_errors"], aud_g["total_hard_errors"])
        self.assertEqual(aud_m["total_relevance_downgrades"], aud_g["total_relevance_downgrades"])

    def test_malformed_and_truncated_gemini_output_fails_safely_with_zero_repair_calls(self) -> None:
        settings = load_settings(AUTOMATION_DIR)
        template = DISCOVERY_PROMPT_MD.read_text(encoding="utf-8")
        cands = _sample_parity_candidates()[:2]

        fake_genai = mock.Mock()
        fake_client = mock.Mock()
        fake_client.models.generate_content.return_value = mock.Mock(
            text='{"executive_summary": "truncated',
            candidates=[mock.Mock(finish_reason="MAX_TOKENS")],
            usage_metadata=mock.Mock(prompt_token_count=400, candidates_token_count=100, total_token_count=500),
        )
        fake_genai.Client.return_value = fake_client
        gp = GeminiProvider(api_key="FAKE_G", settings=settings, genai_module=fake_genai, allow_env_lookup=False)
        bdir = self.tmp_dir / "b_malformed_gemini"
        cons, aud, rc = execute_batched_structured_pipeline(
            template=template,
            selected=cands,
            start_date="2026-11-21",
            end_date="2026-11-27",
            run_date="2026-11-27",
            model="gemini-3.1-flash-lite",
            batch_size=6,
            max_tokens=4500,
            max_total_cost=0.10,
            batch_dir=bdir,
            provider=gp,
            mode_label="Gemini-Malformed",
            input_label="in-memory",
            total_pool_count=len(cands),
            is_sample=True,
            stop_on_critical_provenance=True,
            allow_unknown_pricing=True,
        )
        self.assertEqual(fake_client.models.generate_content.call_count, 1)  # Zero repair retries!
        self.assertEqual(rc, 6)
        self.assertTrue(aud["batch_audits"][0]["malformed_json"])
        self.assertTrue(cons["accounting"]["accounting_check_passed"])
        self.assertEqual(len(cons["validated_records"]), 0)
        self.assertEqual(len(cons["rejected_or_incomplete_records"]), 2)
        self.assertTrue((bdir / "batch_01_raw.json").exists())
        raw_saved = json.loads((bdir / "batch_01_raw.json").read_text(encoding="utf-8"))
        self.assertEqual(raw_saved["raw_content"], '{"executive_summary": "truncated')

    def test_partial_batch_failure_preserves_batch1_and_stops_remaining_batches(self) -> None:
        settings = load_settings(AUTOMATION_DIR)
        template = DISCOVERY_PROMPT_MD.read_text(encoding="utf-8")
        cands = _sample_parity_candidates()
        batch1_ok = {
            "executive_summary": "Batch 1 ok",
            "official_document_gap_note": "None",
            "top_5_valuable_candidate_ids": ["C001"],
            "research_questions": ["Q1"],
            "verification_priorities": ["P1"],
            "records": _equivalent_model_payload()["records"][:2],
        }

        fake_genai = mock.Mock()
        fake_client = mock.Mock()
        fake_client.models.generate_content.side_effect = [
            mock.Mock(
                text=json.dumps(batch1_ok, ensure_ascii=False),
                candidates=[mock.Mock(finish_reason="STOP")],
                usage_metadata=mock.Mock(prompt_token_count=300, candidates_token_count=200, total_token_count=500),
            ),
            RuntimeError("Gemini batch 2 transient 503"),
        ]
        fake_genai.Client.return_value = fake_client
        gp = GeminiProvider(api_key="FAKE_G", settings=settings, genai_module=fake_genai, allow_env_lookup=False)
        bdir = self.tmp_dir / "b_partial"
        cons, aud, rc = execute_batched_structured_pipeline(
            template=template,
            selected=cands,
            start_date="2026-11-21",
            end_date="2026-11-27",
            run_date="2026-11-27",
            model="gemini-3.1-flash-lite",
            batch_size=2,
            max_tokens=4500,
            max_total_cost=0.10,
            batch_dir=bdir,
            provider=gp,
            mode_label="PartialFail",
            input_label="in-memory",
            total_pool_count=len(cands),
            is_sample=True,
            allow_unknown_pricing=True,
        )
        self.assertEqual(rc, 4)
        self.assertEqual(fake_client.models.generate_content.call_count, 2)  # Zero retry of Batch 2
        self.assertTrue(cons["accounting"]["accounting_check_passed"])
        self.assertEqual(len(cons["validated_records"]), 2)
        self.assertEqual(len(cons["unprocessed_records"]), 2)
        self.assertEqual(aud["completed_batches"], [1])
        self.assertEqual(aud["unprocessed_batches"], [2])
        self.assertEqual([r["candidate_id"] for r in cons["unprocessed_records"]], ["C003", "C004"])

    def test_gemini_cli_structured_replay_and_live_structured_mode(self) -> None:
        inbox_replay = self.tmp_dir / "g_replay"
        logs = self.tmp_dir / "g_logs"
        # 1) Offline replay-json with Gemini CLI -> zero API calls, full shared validation
        with mock.patch.object(rg, "INBOX_DIR", inbox_replay), \
             mock.patch.object(rg, "LOG_DIR", logs), \
             mock.patch.object(rg, "PROMPT_FILE", DISCOVERY_PROMPT_MD):
            rc_rep = rg.main([
                "--input-json", str(MISTRAL_SAMPLE_CANDS),
                "--replay-json", str(MISTRAL_SAMPLE_STRUCTURED),
            ])
        self.assertEqual(rc_rep, 0)
        cons_files = [p for p in inbox_replay.glob("gemini_*_local_validation_*.json") if "audit" not in p.name]
        self.assertEqual(len(cons_files), 1)
        cons = json.loads(cons_files[0].read_text(encoding="utf-8"))
        self.assertEqual(cons["meta"]["provider"], "gemini")
        self.assertTrue(cons["accounting"]["accounting_check_passed"])
        self.assertEqual(cons["accounting"]["validated_count"], 8)

        # 2) Mocked live Gemini --structured --allow-unknown-pricing produces structured JSON, audit JSON, and Markdown
        inbox_struct = self.tmp_dir / "g_struct"
        cands = _sample_parity_candidates()
        chk_file = self.tmp_dir / "g_chk.json"
        chk_file.write_text(
            json.dumps({
                "run_date": "2026-11-27",
                "research_window": {"start": "2026-11-21", "end": "2026-11-27", "inclusive": True},
                "sample_mode": True,
                "total_pool_count": len(cands),
                "candidates": cands,
            }),
            encoding="utf-8",
        )
        fake_client = mock.Mock()
        fake_client.models.generate_content.return_value = mock.Mock(
            text=json.dumps(_equivalent_model_payload(), ensure_ascii=False),
            candidates=[mock.Mock(finish_reason="STOP")],
            usage_metadata=mock.Mock(prompt_token_count=900, candidates_token_count=600, total_token_count=1500),
        )
        with mock.patch.object(rg, "INBOX_DIR", inbox_struct), \
             mock.patch.object(rg, "LOG_DIR", logs), \
             mock.patch.object(rg, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.object(rg, "load_dotenv"), \
             mock.patch.dict(os.environ, {"GEMINI_API_KEY": "FAKE_GEMINI_STRUCT_KEY"}, clear=False), \
             mock.patch.object(rg.genai, "Client", return_value=fake_client):
            rc_st = rg.main([
                "--input-json", str(chk_file),
                "--model", "gemini-unpriced-test-model",
                "--structured",
                "--allow-unknown-pricing",
            ])
        self.assertEqual(rc_st, 0)
        self.assertEqual(len(list(inbox_struct.glob("gemini_*_structured_*.json"))), 1)
        self.assertEqual(len(list(inbox_struct.glob("gemini_*_audit_*.json"))), 1)
        md_text = list(inbox_struct.glob("gemini_*_raw_*.md"))[0].read_text(encoding="utf-8")
        self.assertIn("Gemini OSINT Güvenli İş Akışı Raporu", md_text)
        self.assertIn("unknown (unknown_pricing)", md_text)
