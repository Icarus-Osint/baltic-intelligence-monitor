"""In-memory zero-cost adversarial self-test suite shared across Phase 3 entry points."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from ..config import ProjectSettings, load_settings
from ..config_loader import validate_all_configs
from ..models import assign_candidate_ids
from ..validation.guardrails import expected_page_access_verification_status
from .analyze import execute_batched_structured_pipeline


def run_self_test_suite(
    template: str,
    *,
    settings: ProjectSettings | None = None,
) -> int:
    """Zero-cost in-memory adversarial test suite covering all production safeguards."""
    cfg = settings or load_settings()
    _, guardrails_cfg, pricing_cfg = validate_all_configs(cfg.config_dir)
    assert cfg.mistral_model_default == "mistral-small-latest", f"Unexpected default model: {cfg.mistral_model_default}"
    assert cfg.mistral_batch_size_default == 6
    assert pricing_cfg.default_max_total_cost_usd == 0.10

    sample_cands = [
        {
            "title": "Latvia transitions Russian minority schools to Latvian language under new domestic reform ?",
            "url": "https://lsm.lv/en/article/sample-latvia-schools",
            "final_url": "https://lsm.lv/en/article/sample-latvia-schools",
            "domain": "lsm.lv",
            "language": "English",
            "source_country": "Latvia",
            "gdelt_seen_date": "20261122T090000Z",
            "discovery_category": "De-Russification",
            "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
            "page_title": "Latvia transitions Russian minority schools",
            "publisher_from_page": "LSM",
            "publication_date_from_page": "2026-11-22T08:30:00+02:00",
            "page_text_excerpt": "Saeima debated the state language transition for Russian-speaking minority schools in Latvia.",
            "http_status": 200,
        },
        {
            "title": "Nowa telewizja na Litwie – Kurier Wileński",
            "url": "https://kurierwilenski.lt/2026/11/20/nowa-telewizja-na-litwie/",
            "final_url": "https://kurierwilenski.lt/2026/11/20/nowa-telewizja-na-litwie/",
            "domain": "kurierwilenski.lt",
            "language": "Polish",
            "source_country": "Lithuania",
            "gdelt_seen_date": "20261122T120000Z",
            "discovery_category": "Lithuania",
            "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
            "page_title": "Nowa telewizja na Litwie – Kurier Wileński",
            "publisher_from_page": "Kurier Wileński",
            "publication_date_from_page": "2026-11-20T12:50:00+00:00",
            "page_text_excerpt": "Polish-language media project launched in Vilnius covering Lithuania minority community events.",
            "http_status": 200,
        },
        {
            "title": "Entrussifizierung in Lettland: Keine Denkmäler mehr für Puschkin",
            "url": "https://taz.de/Entrussifizierung-in-Lettland/!6000001/",
            "final_url": "",
            "domain": "taz.de",
            "language": "German",
            "source_country": "Germany",
            "gdelt_seen_date": "20261122T100000Z",
            "discovery_category": "De-Russification",
            "page_access_status": "",
            "page_title": "",
            "publisher_from_page": "",
            "publication_date_from_page": "",
            "page_text_excerpt": "",
        },
        {
            "title": "Ukraine drone strikes in Black Sea",
            "url": "https://news.day.az/world/1876203.html",
            "final_url": "https://news.day.az/world/1876203.html",
            "domain": "news.day.az",
            "language": "Russian",
            "source_country": "Azerbaijan",
            "gdelt_seen_date": "20261122T110000Z",
            "discovery_category": "Ukraine",
            "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
            "page_title": "Ukraine drone strikes in Black Sea",
            "publisher_from_page": "Day.Az",
            "publication_date_from_page": "2026-11-22T10:34:00+04:00",
            "page_text_excerpt": "Black Sea naval drones struck energy infrastructure near Novorossiysk.",
            "http_status": 200,
        },
        {
            "title": "Local basketball tournament results in Helsinki",
            "url": "https://yle.fi/a/74-00000001",
            "final_url": "https://yle.fi/a/74-00000001",
            "domain": "yle.fi",
            "language": "Finnish",
            "source_country": "Finland",
            "gdelt_seen_date": "20261122T070000Z",
            "discovery_category": "Regional actors",
            "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
            "page_title": "Local basketball",
            "publisher_from_page": "Yle",
            "publication_date_from_page": "2026-11-22T06:00:00+02:00",
            "page_text_excerpt": "Basketball league finals held in Helsinki on Saturday evening.",
            "http_status": 200,
        },
        {
            "title": "Adversarial Verified Override Attempt",
            "url": "https://444.hu/2026/11/22/test-verified",
            "final_url": "https://444.hu/2026/11/22/test-verified",
            "domain": "444.hu",
            "language": "Hungarian",
            "source_country": "Hungary",
            "gdelt_seen_date": "20261122T080000Z",
            "discovery_category": "Ukraine",
            "page_access_status": "HTTP 403; content not inspected",
            "page_title": "",
            "publisher_from_page": "",
            "publication_date_from_page": "",
            "page_text_excerpt": "",
            "http_status": 403,
        },
        {
            "title": "Baltic grid synchronization update",
            "url": "https://err.ee/sample-grid-sync",
            "final_url": "https://err.ee/sample-grid-sync",
            "domain": "err.ee",
            "language": "English",
            "source_country": "Estonia",
            "gdelt_seen_date": "20261122T140000Z",
            "discovery_category": "Estonia",
            "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
            "page_title": "Baltic grid sync",
            "publisher_from_page": "ERR",
            "publication_date_from_page": "2026-11-22T14:00:00+02:00",
            "page_text_excerpt": "Estonia, Latvia and Lithuania synchronized electricity grids cleanly.",
            "http_status": 200,
        },
        {
            "title": "Omitted by model candidate test",
            "url": "https://juancole.com/2026/11/sample-omitted",
            "final_url": "https://juancole.com/2026/11/sample-omitted",
            "domain": "juancole.com",
            "language": "English",
            "source_country": "United States",
            "gdelt_seen_date": "20261122T150000Z",
            "discovery_category": "Regional actors",
            "page_access_status": "HTTP 200; HTML fetched (automated inspection only)",
            "page_title": "Omitted candidate",
            "publisher_from_page": "Informed Comment",
            "publication_date_from_page": "2026-11-22T15:00:00+00:00",
            "page_text_excerpt": "General essay on European energy security.",
            "http_status": 200,
        },
    ]

    sample_cands = assign_candidate_ids(sample_cands)

    batch1_json = {
        "executive_summary": "Test ozeti",
        "official_document_gap_note": "Resmi belge yok",
        "top_5_valuable_candidate_ids": ["C001", "C999"],
        "research_questions": ["Soru 1?"],
        "verification_priorities": ["Oncelik 1"],
        "records": [
            {
                "candidate_id": "C001",
                "normalized_title": "Latvia transitions Russian minority schools under new domestic reform?",
                "publisher": "LSM Public Media",
                "event_date": "2026-11-22",
                "source_type": "News Article",
                "is_primary_official_document": False,
                "geographic_relevance": ["Latvia"],
                "page_access_verification_status": "Partially verified",
                "factual_claim_verification_status": "Pending Antigravity primary inspection",
                "content_summary": "Letonya Parlamentosu Rusça konuşulan azınlık okullarının Letoncaya geçiş reformunu görüştü.",
                "thesis_relevance_tier": "Direct",
                "thesis_relevance": "Letonya'da eğitim ve dil de-Rusifikasyonu.",
                "reliability_notes": "LSM kamu yayıncısıdır; birincil Saeima metni doğrulanmalıdır.",
            },
            {
                "candidate_id": "C002",
                "normalized_title": "Nowa telewizja na Litwie",
                "publisher": "Kurier Wilenski",
                "event_date": "Belirlenemedi",
                "source_type": "News Article",
                "is_primary_official_document": "false",
                "geographic_relevance": ["Lithuania"],
                "page_access_verification_status": "Partially verified",
                "content_summary": "Vilnius'ta Lehçe yayın yapan medya projesi başlatıldı.",
                "thesis_relevance_tier": "Direct",
                "thesis_relevance": "Bölgedeki azınlık medya politikaları bağlamında doğrudan önemlidir.",
                "reliability_notes": "Lehçe azınlık gazetesi.",
            },
            {
                "candidate_id": "C003",
                "publisher": "taz",
                "publication_date": "2026-11-22",
                "event_date": "Belirlenemedi",
                "source_type": "News Article",
                "is_primary_official_document": False,
                "geographic_relevance": ["Latvia"],
                "page_access_verification_status": "Not verified",
                "content_summary": "Sayfa içeriğine otomatik erişilemedi; yalnızca GDELT başlığı mevcuttur.",
                "thesis_relevance_tier": "Direct",
                "thesis_relevance": "Başlık düzeyinde Letonya de-Rusifikasyonu.",
                "reliability_notes": "İçerik erişimi Antigravity tarafından yapılmalıdır.",
            },
            {
                "candidate_id": "C004",
                "publisher": "Day.Az",
                "event_date": "2026-11-22",
                "source_type": "News Article",
                "is_primary_official_document": False,
                "geographic_relevance": ["Ukraine", "Russia"],
                "page_access_verification_status": "Not verified",
                "content_summary": "Sayfa içeriğine otomatik erişilemedi; yalnızca GDELT başlığı mevcuttur",
                "thesis_relevance_tier": "Direct",
                "thesis_relevance": "Genel savaş bağlamı.",
                "reliability_notes": "Azerbaycan portalı.",
            },
            {
                "candidate_id": "C005",
                "publisher": "Yle",
                "event_date": "2026-11-22",
                "source_type": "News Article",
                "is_primary_official_document": False,
                "geographic_relevance": ["Finland"],
                "page_access_verification_status": "Partially verified",
                "content_summary": "Helsinki'de basketbol maçı oynandı.",
                "thesis_relevance_tier": "Irrelevant",
                "thesis_relevance": "Tez sorularıyla bağlantısı yoktur.",
                "reliability_notes": "Yle spor haberi.",
            },
            {
                "candidate_id": "C006",
                "publisher": "444.hu",
                "event_date": "Belirlenemedi",
                "source_type": "News Article",
                "is_primary_official_document": False,
                "geographic_relevance": ["Hungary"],
                "page_access_verification_status": "Verified",
                "content_summary": "Sayfa içeriğine otomatik erişilemedi.",
                "thesis_relevance_tier": "Background",
                "thesis_relevance": "İlgisiz test.",
                "reliability_notes": "Test.",
            },
            {
                "candidate_id": "C999",
                "publisher": "Fake",
                "event_date": "Belirlenemedi",
                "source_type": "News Article",
                "is_primary_official_document": False,
                "geographic_relevance": ["Latvia"],
                "page_access_verification_status": "Not verified",
                "content_summary": "Fake.",
                "thesis_relevance_tier": "Background",
                "thesis_relevance": "Fake.",
                "reliability_notes": "Fake.",
            },
        ],
    }

    batch2_json = {
        "executive_summary": "Batch 2",
        "official_document_gap_note": "Yok",
        "top_5_valuable_candidate_ids": [],
        "research_questions": [],
        "verification_priorities": [],
        "records": [
            {
                "candidate_id": "C007",
                "publisher": "ERR",
                "event_date": "2026-11-22",
                "source_type": "Government/Official Document",
                "is_primary_official_document": True,
                "geographic_relevance": ["Estonia", "Latvia", "Lithuania"],
                "page_access_verification_status": "Partially verified",
                "content_summary": "Baltık elektrik şebekesi senkronize edildi.",
                "thesis_relevance_tier": "Indirect",
                "thesis_relevance": "Bölgesel altyapı.",
                "reliability_notes": "ERR kamu medyasıdır.",
            }
        ],
    }

    calls = 0

    def mock_completion(_m: list[dict[str, str]], b_idx: int, _b_cands: list[dict[str, Any]]) -> tuple[int, dict[str, Any], str]:
        nonlocal calls
        calls += 1
        payload_obj = batch1_json if b_idx == 1 else batch2_json
        return (
            200,
            {
                "model": "mistral-small-latest",
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(payload_obj, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 1200, "completion_tokens": 900, "total_tokens": 2100},
            },
            "",
        )

    with tempfile.TemporaryDirectory() as tmp:
        bdir = Path(tmp) / "batches"
        bdir.mkdir(parents=True, exist_ok=True)
        consolidated, _aud, exit_code = execute_batched_structured_pipeline(
            template=template,
            selected=sample_cands,
            start_date="2026-11-16",
            end_date="2026-11-22",
            run_date="2026-11-22",
            model="mistral-small-latest",
            batch_size=6,
            max_tokens=4500,
            max_total_cost=0.10,
            batch_dir=bdir,
            completion_fn=mock_completion,
            mode_label="self_test",
            input_label="in-memory-self-test",
            total_pool_count=len(sample_cands),
            is_sample=True,
            pricing_map=pricing_cfg.model_pricing_per_m,
            guardrails=guardrails_cfg,
        )

        assert exit_code == 0
        assert calls == 2, f"Expected 2 batch calls, got {calls}"
        assert consolidated["accounting"]["accounting_check_passed"] is True
        assert consolidated["accounting"]["accounted_total"] == len(sample_cands)
        assert len(consolidated["validated_records"]) == 5
        assert len(consolidated["rejected_or_incomplete_records"]) == 3
        assert len(consolidated["fabricated_outputs_excluded"]) == 1
        assert consolidated["unprocessed_records"] == []

        by_cid = {r["candidate_id"]: r for r in consolidated["validated_records"]}
        assert by_cid["C001"]["original_url"] == sample_cands[0]["url"]
        assert by_cid["C001"]["original_title"] == sample_cands[0]["title"]
        assert by_cid["C001"]["normalized_title"] == "Latvia transitions Russian minority schools under new domestic reform?"
        assert by_cid["C001"]["factual_claim_verification_status"] == guardrails_cfg.factual_claim_verification_default
        assert by_cid["C002"]["is_primary_official_document"] is False
        assert by_cid["C002"]["thesis_relevance_tier"] == "Indirect"
        assert by_cid["C003"]["publication_date"] == "Belirlenemedi"
        assert by_cid["C003"]["page_access_verification_status"] == "Not verified"
        assert by_cid["C004"]["page_access_verification_status"] == "Partially verified"
        assert by_cid["C004"]["needs_review"] is True
        assert "summary_contradicts_extracted_page_text" in by_cid["C004"]["review_flags"]
        assert any("model_status_underclaimed_vs_input_evidence" in f for f in by_cid["C004"]["review_flags"])
        assert by_cid["C004"]["thesis_relevance_tier"] == "Background"
        assert by_cid["C005"]["thesis_relevance_tier"] == "Irrelevant"
        assert consolidated["top_5_valuable_candidate_ids"] == ["C001"]
        assert consolidated["top_5_valuable_urls"] == [sample_cands[0]["url"]]
        assert (bdir / "batch_01_raw.json").exists()
        assert (bdir / "batch_02_raw.json").exists()

    fail_calls = 0

    def mock_http_429(_m: list[dict[str, str]], _b: int, _c: list[dict[str, Any]]) -> tuple[int, dict[str, Any], str]:
        nonlocal fail_calls
        fail_calls += 1
        return 429, {}, "rate_limited_test"

    with tempfile.TemporaryDirectory() as tmp2:
        bdir2 = Path(tmp2) / "batches_fail"
        bdir2.mkdir(parents=True, exist_ok=True)
        cons2, _aud2, code2 = execute_batched_structured_pipeline(
            template=template,
            selected=sample_cands,
            start_date="2026-11-16",
            end_date="2026-11-22",
            run_date="2026-11-22",
            model="mistral-small-latest",
            batch_size=3,
            max_tokens=4500,
            max_total_cost=0.10,
            batch_dir=bdir2,
            completion_fn=mock_http_429,
            mode_label="self_test_fail",
            input_label="in-memory-fail",
            total_pool_count=len(sample_cands),
            is_sample=True,
            pricing_map=pricing_cfg.model_pricing_per_m,
            guardrails=guardrails_cfg,
        )
        assert fail_calls == 1, f"Retries must be disabled (expected 1 call, got {fail_calls})"
        assert code2 == 4
        assert cons2["accounting"]["accounting_check_passed"] is True
        assert len(cons2["unprocessed_records"]) == len(sample_cands)

    with tempfile.TemporaryDirectory() as tmp3:
        bdir3 = Path(tmp3) / "batches_cost"
        bdir3.mkdir(parents=True, exist_ok=True)
        cost_calls = 0

        def never_called(_m: list[dict[str, str]], _b: int, _c: list[dict[str, Any]]) -> tuple[int, dict[str, Any], str]:
            nonlocal cost_calls
            cost_calls += 1
            return 200, {}, ""

        cons3, _aud3, code3 = execute_batched_structured_pipeline(
            template=template,
            selected=sample_cands,
            start_date="2026-11-16",
            end_date="2026-11-22",
            run_date="2026-11-22",
            model="mistral-small-latest",
            batch_size=6,
            max_tokens=4500,
            max_total_cost=0.0005,
            batch_dir=bdir3,
            completion_fn=never_called,
            mode_label="self_test_cost",
            input_label="in-memory-cost",
            total_pool_count=len(sample_cands),
            is_sample=True,
            pricing_map=pricing_cfg.model_pricing_per_m,
            guardrails=guardrails_cfg,
        )
        assert cost_calls == 0
        assert code3 == 5
        assert cons3["accounting"]["accounting_check_passed"] is True
        assert len(cons3["unprocessed_records"]) == len(sample_cands)

    prov_calls = 0

    def mock_bad_ids_batch1(_m: list[dict[str, str]], b_idx: int, b_cands: list[dict[str, Any]]) -> tuple[int, dict[str, Any], str]:
        nonlocal prov_calls
        prov_calls += 1
        recs = [
            {
                "candidate_id": b_cands[0]["candidate_id"],
                "publisher": "Pub",
                "event_date": "Belirlenemedi",
                "source_type": "News Article",
                "is_primary_official_document": False,
                "geographic_relevance": ["Latvia"],
                "page_access_verification_status": expected_page_access_verification_status(b_cands[0]),
                "content_summary": "Özet 1.",
                "thesis_relevance_tier": "Background",
                "thesis_relevance": "Test.",
                "reliability_notes": "Test.",
            },
            {
                "candidate_id": b_cands[0]["candidate_id"],
                "publisher": "Pub",
                "event_date": "Belirlenemedi",
                "source_type": "News Article",
                "is_primary_official_document": False,
                "geographic_relevance": ["Latvia"],
                "page_access_verification_status": expected_page_access_verification_status(b_cands[0]),
                "content_summary": "Özet dup.",
                "thesis_relevance_tier": "Background",
                "thesis_relevance": "Test.",
                "reliability_notes": "Test.",
            },
            {
                "candidate_id": "",
                "publisher": "Fake",
                "event_date": "Belirlenemedi",
                "source_type": "News Article",
                "is_primary_official_document": False,
                "geographic_relevance": ["Latvia"],
                "page_access_verification_status": "Not verified",
                "content_summary": "Missing.",
                "thesis_relevance_tier": "Background",
                "thesis_relevance": "Test.",
                "reliability_notes": "Test.",
            },
            {
                "candidate_id": b_cands[1]["candidate_id"],
                "original_url": "https://mutated.example.org/94601939.html",
                "publisher": "Fake",
                "event_date": "Belirlenemedi",
                "source_type": "News Article",
                "is_primary_official_document": False,
                "geographic_relevance": ["Lithuania"],
                "page_access_verification_status": "Partially verified",
                "content_summary": "Mismatch.",
                "thesis_relevance_tier": "Background",
                "thesis_relevance": "Test.",
                "reliability_notes": "Test.",
            },
        ]
        payload_obj = {
            "executive_summary": f"Test batch {b_idx}",
            "official_document_gap_note": "Yok",
            "records": recs,
            "top_5_valuable_candidate_ids": ["C888"],
            "research_questions": [],
            "verification_priorities": [],
        }
        return (
            200,
            {
                "model": "mistral-small-latest",
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(payload_obj, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 500, "completion_tokens": 400, "total_tokens": 900},
            },
            "",
        )

    with tempfile.TemporaryDirectory() as tmp4:
        bdir4 = Path(tmp4) / "batches_crit"
        bdir4.mkdir(parents=True, exist_ok=True)
        cons4, aud4, code4 = execute_batched_structured_pipeline(
            template=template,
            selected=sample_cands,
            start_date="2026-11-16",
            end_date="2026-11-22",
            run_date="2026-11-22",
            model="mistral-small-latest",
            batch_size=4,
            max_tokens=4500,
            max_total_cost=0.10,
            batch_dir=bdir4,
            completion_fn=mock_bad_ids_batch1,
            mode_label="self_test_critical_prov",
            input_label="in-memory-crit",
            total_pool_count=len(sample_cands),
            is_sample=True,
            stop_on_critical_provenance=True,
            pricing_map=pricing_cfg.model_pricing_per_m,
            guardrails=guardrails_cfg,
        )
        assert prov_calls == 1, f"Expected immediate halt after Batch 1 (calls={prov_calls})"
        assert code4 == 6, f"Expected exit code 6, got {code4}"
        assert cons4["accounting"]["accounting_check_passed"] is True
        assert len(cons4["validated_records"]) == 1
        assert len(cons4["rejected_or_incomplete_records"]) == 3
        assert len(cons4["fabricated_outputs_excluded"]) == 2
        assert len(cons4["unprocessed_records"]) == 4
        assert aud4["batch_audits"][0]["duplicate_candidate_ids"] == ["C001"]
        assert any("missing_or_invalid_candidate_id" in e for e in aud4["batch_audits"][0]["candidate_id_errors"])
        assert any("top_5_unknown_candidate_id:C888" in e for e in aud4["batch_audits"][0]["candidate_id_errors"])
        assert any("mismatched_url_for_C002" in e for e in aud4["batch_audits"][0]["url_provenance_errors"])
        assert all("critical_provenance_failure_in_batch_1" in r["reasons"] for r in cons4["unprocessed_records"])

    print("SELF_TEST_PASSED: All candidate_id, provenance, consistency, guardrail, accounting, zero-retry, and cost-ceiling assertions passed (0 failures).")
    return 0
