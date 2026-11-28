"""Offline regression tests for Phase 5B.1 multilingual guardrails, summary consistency, inspection states, and HTML decoding."""

from __future__ import annotations

import json
from unittest import mock

import run_mistral_research as rm
from osint_agent.config import load_settings
from osint_agent.export import render_consolidated_markdown
from osint_agent.gdelt_collector import inspect_page_metadata
from osint_agent.http_client import HttpClient, build_page_http_policy, resolve_response_encoding
from osint_agent.pipeline.analyze import build_structured_messages, execute_batched_structured_pipeline
from osint_agent.validation import (
    check_access_narrative_consistency,
    check_geographic_grounding,
    evaluate_thesis_relevance_guardrail,
    synthesize_consolidated_output,
    validate_structured_batch,
)
from tests.helpers import AUTOMATION_DIR, DISCOVERY_PROMPT_MD, OfflineTestCase


def _make_record(cand_id: str, url: str, domain: str, **overrides) -> dict:
    rec = {
        "candidate_id": cand_id,
        "original_url": url,
        "final_url": url,
        "original_title": "Test Title",
        "normalized_title": "",
        "publisher": domain,
        "publisher_domain": domain,
        "publisher_country": "Latvia",
        "publication_language": "English",
        "publication_date": "2026-11-28",
        "event_date": "2026-11-28",
        "source_type": "News Article",
        "is_primary_official_document": False,
        "geographic_relevance": ["Letonya"],
        "page_access_verification_status": "Partially verified",
        "factual_claim_verification_status": rm.FACTUAL_CLAIM_VERIFICATION_DEFAULT,
        "verification_status": "Partially verified",
        "content_summary": "Summary from page text.",
        "thesis_relevance_tier": "Indirect",
        "thesis_relevance": "Dolayli iliski.",
        "reliability_notes": "Automated pre-check only.",
    }
    rec.update(overrides)
    return rec


class Phase5B1MultilingualAndEncodingTests(OfflineTestCase):
    def test_multilingual_geographic_grounding_positive_across_nine_languages(self) -> None:
        positive_cases = [
            # Confirmed Phase 5B false positives: Slovak (C004) & Latvian (C036)
            (
                "Slovak C004",
                ["Letonya", "Rusya"],
                {
                    "title": "Po narušení lotyšského vzdušného priestoru neznámym dronom vzlietli stíhačky NATO",
                    "page_text_excerpt": "Lotyšská armáda nasadila záchytný dron pri hraniciach.",
                    "source_country": "Slovak Republic",
                },
            ),
            (
                "Latvian C036",
                ["Estonya", "Litvanya"],
                {
                    "title": "Igaunijas prezidente pārdzīvo par Narvu . Lietuvā tauta pierod pie 5 % aizsardzības budžeta",
                    "page_text_excerpt": "",
                    "source_country": "Latvia",
                },
            ),
            # English
            ("English", ["Estonia", "Latvia", "Lithuania"], {"title": "Estonia, Latvia and Lithuania sign joint declaration"}),
            # Estonian
            ("Estonian", ["Estonya", "Letonya", "Litvanya"], {"title": "Eesti, Läti ja Leedu peaministrid kohtusid Tartus"}),
            # Lithuanian
            ("Lithuanian", ["Estonya", "Letonya", "Litvanya"], {"title": "Estijos, Latvijos ir Lietuvos atstovai Rygoje ir Kaune"}),
            # Russian
            ("Russian C039", ["Letonya", "Estonya", "Litvanya"], {"title": "Девять депутатов Латвии обсудили Эстонии и Литвы опыт в Риге"}),
            # Ukrainian
            ("Ukrainian", ["Estonya", "Letonya", "Litvanya"], {"title": "Естонія, Латвія та Литва узгодили спільну позицію"}),
            # Polish
            ("Polish", ["Estonya", "Letonya", "Litvanya"], {"title": "W Estonii, na Łotwie i Litwie rozpoczęto reformy"}),
            # Turkish
            ("Turkish", ["Estonya", "Letonya", "Litvanya"], {"title": "Estonya, Letonya ve Litvanya parlamentoları toplandı"}),
        ]
        for label, geo_claim, cand in positive_cases:
            errs = check_geographic_grounding(geo_claim, cand)
            self.assertEqual(errs, [], f"{label} unexpectedly failed geographic grounding: {errs}")

    def test_geographic_grounding_rejects_unsupported_claims_and_publisher_country_leakage(self) -> None:
        # UK negative-control C003 claiming Baltic states MUST fail
        c003_cand = {
            "title": "Warning as weight - loss jabs putting Coventry recycling workers in real danger",
            "page_text_excerpt": "A Coventry recycling firm has warned of discarded weight-loss jabs.",
            "source_country": "United Kingdom",
        }
        self.assertEqual(check_geographic_grounding(["Letonya"], c003_cand), ["ungrounded_country:Letonya"])
        self.assertEqual(check_geographic_grounding(["Estonya"], c003_cand), ["ungrounded_country:Estonya"])

        # Publisher country = Latvia writing purely about UK domestic transport MUST NOT ground Latvia!
        lv_publisher_uk_story = {
            "title": "London underground workers vote on winter strike schedule",
            "page_text_excerpt": "Transport unions in London announced talks with city officials.",
            "source_country": "Latvia",
        }
        self.assertEqual(check_geographic_grounding(["Letonya"], lv_publisher_uk_story), ["ungrounded_country:Letonya"])

        # Unrelated Polish text mentioning Warsaw must NOT ground Estonia or Lithuania
        unrelated_pl = {
            "title": "Nowy raport gospodarczy opublikowany w Warszawie",
            "page_text_excerpt": "Ekonomiści omówili inflację w Europie Środkowej.",
            "source_country": "Poland",
        }
        self.assertEqual(check_geographic_grounding(["Estonia"], unrelated_pl), ["ungrounded_country:Estonia"])

    def test_derussification_evidence_conservative_and_uninspected_capping(self) -> None:
        # 1) Country mention alone (e.g. C004 NATO drone over Latvia) drops Direct -> Background (NOT Indirect)
        c004 = {
            "title": "Po narušení lotyšského vzdušného priestoru neznámym dronom vzlietli stíhačky NATO",
            "page_text_excerpt": "Lotyšská armáda nasadila záchytný dron.",
            "inspection_state": "inspected",
        }
        tier_c004, warn_c004, note_c004 = evaluate_thesis_relevance_guardrail(c004, "Direct")
        self.assertEqual(tier_c004, "Background")
        self.assertIn("baltic_overclaim_prevented:Direct->Background", warn_c004)
        self.assertNotIn("açık Estonya/Letonya odağı bulunamadı", note_c004)

        # 2) Bare mention of Russian language in non-policy cultural piece MUST NOT qualify as Direct
        cultural = {
            "title": "Latvia hosts Russian theatre festival in Riga this weekend",
            "page_text_excerpt": "Russian actors performed classical plays on stage in Riga.",
            "inspection_state": "inspected",
        }
        tier_cult, _, _ = evaluate_thesis_relevance_guardrail(cultural, "Direct")
        self.assertEqual(tier_cult, "Background")

        # 3) Contextual Russian/Latvian language policy on INSPECTED page retains Direct
        inspected_policy = {
            "title": "Почему русский есть , а латышского нет ? Девять депутатов Латвии призвали к ответу",
            "page_text_excerpt": "В парламенте Латвии обсудили государственный язык и школьную языковую политику.",
            "inspection_state": "inspected",
        }
        tier_insp, warn_insp, _ = evaluate_thesis_relevance_guardrail(inspected_policy, "Direct")
        self.assertEqual(tier_insp, "Direct")
        self.assertEqual(warn_insp, [])

        # 4) C039 UNINSPECTED (headline-only) Russian de-Russification candidate MUST stay capped at Indirect
        c039_uninspected = {
            "title": "Почему русский есть , а латышского нет ? Девять депутатов Латвии призвали к ответу президента",
            "page_text_excerpt": "",
            "inspection_state": "not_inspected",
            "page_access_status": "Not inspected (beyond inspection limit)",
        }
        tier_c039, warn_c039, note_c039 = evaluate_thesis_relevance_guardrail(c039_uninspected, "Direct")
        self.assertEqual(tier_c039, "Indirect")
        self.assertIn("uninspected_direct_capped_to_indirect", warn_c039)
        self.assertIn("not_inspected", note_c039)

    def test_deterministic_executive_summary_and_inspection_state_accuracy(self) -> None:
        settings = load_settings(AUTOMATION_DIR)
        cands = [
            {
                "candidate_id": "C001",
                "title": "Latvia NATO defense patrol update",
                "url": "https://lsm.lv/p5b1-1",
                "domain": "lsm.lv",
                "language": "English",
                "source_country": "Latvia",
                "inspection_state": "inspected",
                "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
                "page_text_excerpt": "Latvian defense forces monitored national airspace.",
                "publication_date_from_page": "2026-11-28",
            },
            {
                "candidate_id": "C002",
                "title": "Estonia language law reform debated in Riigikogu",
                "url": "https://err.ee/p5b1-2",
                "domain": "err.ee",
                "language": "English",
                "source_country": "Estonia",
                "inspection_state": "not_inspected",
                "page_access_status": "Not inspected (beyond inspection limit)",
                "page_text_excerpt": "",
                "publication_date_from_page": "",
            },
        ]

        # Payload includes raw executive summary claiming 2 Direct records AND misdescribes not_inspected as inaccessible
        model_payload = {
            "executive_summary": "Model raw claim: 2 Direct candidates found.",
            "official_document_gap_note": "Resmi belge yok.",
            "top_5_valuable_candidate_ids": ["C001", "C002"],
            "research_questions": ["Q1?"],
            "verification_priorities": ["P1"],
            "records": [
                _make_record(
                    "C001",
                    "https://lsm.lv/p5b1-1",
                    "lsm.lv",
                    geographic_relevance=["Letonya"],
                    thesis_relevance_tier="Direct",  # Overclaim -> Background
                    content_summary="Latvian defense patrol update.",
                ),
                _make_record(
                    "C002",
                    "https://err.ee/p5b1-2",
                    "err.ee",
                    geographic_relevance=["Estonya"],
                    page_access_verification_status="Not verified",
                    verification_status="Not verified",
                    thesis_relevance_tier="Direct",  # Uninspected -> capped Indirect
                    content_summary="Sayfa içeriğine otomatik erişilemedi; yalnızca GDELT başlığı mevcuttur.",
                ),
            ],
        }
        batch_out = validate_structured_batch(json.dumps(model_payload, ensure_ascii=False), "stop", cands, batch_index=1)
        by_cid = {r["candidate_id"]: r for r in batch_out["validated_records"]}
        self.assertEqual(by_cid["C001"]["inspection_state"], "inspected")
        self.assertEqual(by_cid["C002"]["inspection_state"], "not_inspected")
        self.assertIn("uninspected_misdescribed_as_inaccessible", by_cid["C002"]["review_flags"])

        # Accurate not_inspected narrative MUST NOT raise review flag
        ok_audit = {
            "contradictory_summary_flags": [],
            "headline_only_inference_warnings": [],
        }
        clean_flags = check_access_narrative_consistency(
            cands[1],
            {
                "content_summary": "Sayfa henüz otomatik olarak incelenmedi (denetim sınırı dışında); yalnızca GDELT başlığı mevcuttur.",
                "thesis_relevance": "Başlık düzeyinde bağlam.",
                "reliability_notes": "İncelenmedi.",
            },
            "b1_r2",
            "C002",
            ok_audit,
        )
        self.assertEqual(clean_flags, [])

        # Prompts explicitly include inspection_state and 3-state guidance
        msgs = build_structured_messages("Template", cands, "2026-11-22", "2026-11-28", "2026-11-28")
        self.assertIn("inspection_state='not_inspected'", msgs[0]["content"])
        self.assertIn('"inspection_state": "not_inspected"', msgs[1]["content"])

        meta_info = {
            "provider": "mistral",
            "execution_mode": "offline_replay",
            "run_date": "2026-11-28",
            "start_date": "2026-11-22",
            "end_date": "2026-11-28",
            "requested_model": "mistral-small-latest",
            "actual_model": "mistral-small-latest",
            "batch_size": 4,
            "planned_batch_count": 1,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "estimated_cost_usd": 0.0,
            "max_total_cost_usd": 0.02,
            "historical_live_prompt_tokens": 3792,
            "historical_live_completion_tokens": 2101,
            "historical_live_total_tokens": 5893,
            "historical_live_cost_usd": 0.0018294,
        }
        consolidated, audit = synthesize_consolidated_output(
            cands,
            [batch_out],
            batch_out["validated_records"],
            batch_out["rejected_or_incomplete_records"],
            [],
            [],
            meta_info,
        )
        self.assertEqual(consolidated["model_raw_executive_summary"], "Model raw claim: 2 Direct candidates found.")
        self.assertIn("Doğrudan/Direct: 0", consolidated["executive_summary"])
        self.assertIn("Dolaylı/Indirect: 1", consolidated["executive_summary"])
        self.assertIn("Arka plan/Background: 1", consolidated["executive_summary"])
        self.assertIn("inspected=1, not_inspected=1, inaccessible=0", consolidated["executive_summary"])
        self.assertEqual(consolidated["summary_counts"]["inspection_states"], {"inspected": 1, "not_inspected": 1, "inaccessible": 0})
        md_text = render_consolidated_markdown(consolidated, audit)
        self.assertIn("Genel Değerlendirme (Deterministik Doğrulama Özeti)", md_text)
        self.assertIn("Ham Model Özeti (Doğrulanmamış Model Çıktısı", md_text)
        self.assertIn("not_inspected (henüz incelenmedi — denetim sınırı dışında)", md_text)
        self.assertIn("Tarihsel Canlı API Kullanımı / Maliyeti", md_text)

    def test_html_encoding_fixtures_six_languages_without_network(self) -> None:
        settings = load_settings(AUTOMATION_DIR)
        policy = build_page_http_policy(settings)
        client = HttpClient(policy=policy)

        # Headerless UTF-8 with ISO-8859-1 requests fallback covering LV, EE, LT, RU, SK, TR characters
        multilingual_text = (
            "LV:āčēģīķļņšūž EE:äöõü LT:ąčęėįšųūž "
            "RU:Почему русский язык SK:Rozzúrení lídri lotyšského TR:çğıİöşü"
        )
        html_utf8 = (
            f"<html><head><title>Çok Dilli Test - čšž</title></head>"
            f"<body><article>{multilingual_text}</article></body></html>"
        ).encode("utf-8")

        mock_stream_resp = mock.Mock(
            status_code=200,
            url="https://spravy.pozri.sk/clanok/test",
            headers={"Content-Type": "text/html"},  # Notice no charset!
            encoding="ISO-8859-1",
            apparent_encoding="utf-8",
            iter_content=mock.Mock(return_value=iter([html_utf8])),
            close=mock.Mock(),
        )
        with mock.patch("requests.Session.request", return_value=mock_stream_resp):
            inspected = inspect_page_metadata(
                {"candidate_id": "C004", "url": "https://spravy.pozri.sk/clanok/test", "domain": "spravy.pozri.sk"},
                settings=settings,
                client=client,
            )
        self.assertEqual(inspected["inspection_state"], "inspected")
        self.assertEqual(inspected["page_title"], "Çok Dilli Test - čšž")
        self.assertIn("Rozzúrení lídri lotyšského", inspected["page_text_excerpt"])
        self.assertIn("LV:āčēģīķļņšūž", inspected["page_text_excerpt"])
        self.assertIn("TR:çğıİöşü", inspected["page_text_excerpt"])
        self.assertIn("RU:Почему русский язык", inspected["page_text_excerpt"])
        self.assertNotIn("Ã", inspected["page_text_excerpt"])

        # Explicit BOM, <meta charset>, and legacy single-byte encodings (windows-1250, windows-1251, windows-1254)
        bom_bytes = b"\xef\xbb\xbf<html><title>BOM UTF8</title></html>"
        self.assertEqual(resolve_response_encoding(mock.Mock(headers={}), bom_bytes), "utf-8-sig")

        sk_win1250 = b"<html><head><meta charset='windows-1250'></head><body>Po naru\x9aen\xed loty\x9ask\xe9ho</body></html>"
        self.assertEqual(
            resolve_response_encoding(mock.Mock(headers={"Content-Type": "text/html"}, encoding="ISO-8859-1"), sk_win1250).lower(),
            "windows-1250",
        )
        self.assertIn("lotyšského", sk_win1250.decode("windows-1250"))

        ru_win1251 = b"<html><body>\xcf\xee\xf7\xe5\xec\xf3 \xf0\xf3\xf1\xf1\xea\xe8\xe9</body></html>"
        ru_enc = resolve_response_encoding(
            mock.Mock(headers={"Content-Type": "text/html; charset=windows-1251"}, encoding="windows-1251"),
            ru_win1251,
        )
        self.assertEqual(ru_enc.lower(), "windows-1251")
        self.assertIn("Почему русский", ru_win1251.decode(ru_enc))

        tr_win1254 = b"<html><body>Estonya ve Letonya g\xfcndemi \xe7\xf6z\xfcm\xfc \xfe\xfcphe \xf0</body></html>"
        tr_enc = resolve_response_encoding(
            mock.Mock(headers={"Content-Type": "text/html; charset=windows-1254"}, encoding="windows-1254"),
            tr_win1254,
        )
        self.assertEqual(tr_enc.lower(), "windows-1254")
        self.assertIn("gündemi çözümü şüphe ğ", tr_win1254.decode(tr_enc))
