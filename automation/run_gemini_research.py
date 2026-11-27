"""Collect recent Baltic OSINT candidates from GDELT and analyze them with Gemini Free Tier.

This is a discovery-and-triage workflow, NOT a Deep Research replacement.
It does not claim independent verification of source claims. Antigravity should
open and verify the selected original pages in the next stage.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from google import genai

AUTOMATION_DIR = Path(__file__).resolve().parent
if str(AUTOMATION_DIR) not in sys.path:
    sys.path.insert(0, str(AUTOMATION_DIR))

from osint_agent import (  # noqa: E402
    DEFAULT_GDELT_SEARCHES,
    ProjectSettings,
    allocate_output_path,
    build_gemini_http_options,
    collect_gdelt_categories,
    collect_gdelt_query,
    compute_date_window,
    configure_logging,
    inspect_page_metadata,
    load_env_secret,
    load_settings,
    log_exception_redacted,
    normalize_url_for_comparison,
    walk_jsonld,
)

_BASE_SETTINGS = load_settings(AUTOMATION_DIR)
ROOT = _BASE_SETTINGS.root_dir
INBOX_DIR = _BASE_SETTINGS.gemini_inbox_dir
PROMPT_FILE = _BASE_SETTINGS.prompt_file
LOG_DIR = _BASE_SETTINGS.log_dir
ENV_FILE = _BASE_SETTINGS.env_file
TZ = _BASE_SETTINGS.tz
MODEL_DEFAULT = _BASE_SETTINGS.gemini_model_default
GDELT_URL = _BASE_SETTINGS.gdelt_url
USER_AGENT = _BASE_SETTINGS.user_agent
MAX_PER_QUERY = _BASE_SETTINGS.gdelt_max_per_query
MAX_UNIQUE_CANDIDATES = _BASE_SETTINGS.max_unique_candidates
MAX_PAGES_TO_INSPECT = _BASE_SETTINGS.max_pages_to_inspect
PAGE_TEXT_LIMIT = _BASE_SETTINGS.page_text_limit
SEARCHES = list(DEFAULT_GDELT_SEARCHES)


def _runtime_settings() -> ProjectSettings:
    base = load_settings(AUTOMATION_DIR)
    return replace(
        base,
        root_dir=ROOT,
        automation_dir=AUTOMATION_DIR,
        env_file=ENV_FILE,
        prompt_file=PROMPT_FILE,
        log_dir=LOG_DIR,
        gemini_inbox_dir=INBOX_DIR,
        tz=TZ,
        gdelt_url=GDELT_URL,
        user_agent=USER_AGENT,
        gdelt_max_per_query=MAX_PER_QUERY,
        max_unique_candidates=MAX_UNIQUE_CANDIDATES,
        max_pages_to_inspect=MAX_PAGES_TO_INSPECT,
        page_text_limit=PAGE_TEXT_LIMIT,
    )


def setup_logging(secrets: tuple[str, ...] = ()):
    return configure_logging(LOG_DIR, "gemini_free_run", TZ, secrets=secrets, force=True)


def output_path(prefix: str, run_date: str, suffix: str) -> Path:
    return allocate_output_path(INBOX_DIR, prefix, run_date, suffix, tz=TZ)


def date_window() -> tuple[datetime, datetime, str, str]:
    return compute_date_window(TZ)


def normalize_url(url: str) -> str:
    return normalize_url_for_comparison(url)


def gdelt_search(query: str, start_utc: datetime, end_utc: datetime, category: str):
    return collect_gdelt_query(
        query,
        start_utc,
        end_utc,
        category,
        settings=_runtime_settings(),
        sleep_fn=lambda secs: time.sleep(secs),
    )


def inspect_page(candidate: dict[str, Any]) -> dict[str, Any]:
    return inspect_page_metadata(candidate, settings=_runtime_settings())


def build_model_prompt(template: str, candidates: list[dict[str, Any]], start_date: str, end_date: str, run_date: str) -> str:
    payload = []
    for item in candidates:
        payload.append({
            "title_from_gdelt": item.get("title"),
            "original_url": item.get("url"),
            "normalized_url_for_comparison": item.get("normalized_url", normalize_url(str(item.get("url") or ""))),
            "final_url_after_redirect": item.get("final_url", ""),
            "publisher_domain": item.get("domain"),
            "publisher_from_page": item.get("publisher_from_page", ""),
            "language": item.get("language"),
            "source_country": item.get("source_country"),
            "gdelt_seen_date_not_publication_date": item.get("gdelt_seen_date"),
            "discovery_category": item.get("discovery_category"),
            "page_access_status": item.get("page_access_status"),
            "page_title": item.get("page_title"),
            "publication_date_from_page": item.get("publication_date_from_page"),
            "page_text_excerpt": item.get("page_text_excerpt"),
        })
    source_blob = json.dumps(payload, ensure_ascii=False, indent=2)
    return (
        template.replace("{START_DATE}", start_date)
        .replace("{END_DATE}", end_date)
        .replace("{RUN_DATE}", run_date)
        .replace("{CANDIDATE_COUNT}", str(len(candidates)))
        + "\n\n## GDELT tarafından bulunan aday kayıtlar\n"
        + "Aşağıdaki JSON tek kaynak keşif havuzudur. JSON'da olmayan URL veya kaynak ekleme.\n\n"
        + source_blob
    )


def main() -> int:
    cfg = _runtime_settings()
    _, redactor = setup_logging()

    api_key = load_env_secret("GEMINI_API_KEY", env_file=cfg.env_file, load_dotenv_fn=load_dotenv)
    if api_key:
        redactor.add_secret(api_key)
    if not api_key:
        logging.error("GEMINI_API_KEY bulunamadı. automation/.env dosyasını kontrol edin.")
        return 2
    if not cfg.prompt_file.exists():
        logging.error("Prompt dosyası bulunamadı: %s", cfg.prompt_file)
        return 2

    start_utc, end_utc, start_date, end_date = date_window()
    run_date = end_date
    cfg.gemini_inbox_dir.mkdir(parents=True, exist_ok=True)
    template = cfg.prompt_file.read_text(encoding="utf-8")
    model = os.getenv("GEMINI_MODEL", MODEL_DEFAULT).strip() or MODEL_DEFAULT

    logging.info("Ücretsiz kaynak keşif akışı başlatılıyor. Model: %s", model)
    logging.info("Araştırma dönemi: %s – %s (Türkiye takvim günleri)", start_date, end_date)
    logging.info("1/3: GDELT üzerinden çok dilli haber adayları aranıyor.")

    collection = collect_gdelt_categories(
        SEARCHES,
        start_utc,
        end_utc,
        settings=cfg,
        sleep_fn=lambda secs: time.sleep(secs),
        query_fn=gdelt_search,
    )
    for diag in collection.diagnostics:
        logging.info("%s sorgusu: %d aday (%s)", diag.category, diag.returned_count, diag.status)

    candidates = collection.candidates
    if not candidates:
        if collection.all_queries_failed:
            logging.error("Tüm GDELT sorguları başarısız oldu (%d kapsam boşluğu). Gemini çağrılmadı.", len(collection.coverage_gaps))
        else:
            logging.error("GDELT bu tarih aralığı ve sorgular için aday döndürmedi. Gemini çağrılmadı.")
        return 3
    logging.info("Toplam benzersiz aday: %d", len(candidates))

    inspect_limit = min(cfg.max_pages_to_inspect, len(candidates))
    logging.info("2/3: İlk %d aday sayfası otomatik olarak kontrol ediliyor.", inspect_limit)
    inspected: list[dict[str, Any]] = []
    for index, item in enumerate(candidates[: cfg.max_pages_to_inspect], start=1):
        inspected.append(inspect_page(item))
        if index % 10 == 0:
            logging.info("Sayfa kontrolü: %d/%d", index, inspect_limit)
        time.sleep(0.2)
    inspected.extend(candidates[cfg.max_pages_to_inspect:])

    candidates_file = output_path("gdelt_candidates", run_date, "json")
    candidates_file.write_text(json.dumps({
        "run_date": run_date,
        "research_window": {"start": start_date, "end": end_date, "inclusive": True},
        "discovery_source": "GDELT DOC 2.0 API",
        "note": "GDELT is a discovery index, not a comprehensive or authoritative source register. Page checks are automated and do not prove factual accuracy.",
        "collector_diagnostics": collection.to_diagnostics_payload(),
        "coverage_gaps": collection.coverage_gaps,
        "candidates": inspected,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    logging.info("Ham aday envanteri kaydedildi: %s", candidates_file)

    logging.info("3/3: Gemini Free Tier modeli adayları tez odağına göre sınıflandırıyor.")
    prompt = build_model_prompt(template, inspected, start_date, end_date, run_date)
    try:
        client = genai.Client(api_key=api_key, http_options=build_gemini_http_options(cfg.gemini_timeout_ms))
        response = client.models.generate_content(model=model, contents=prompt)
        report = (response.text or "").strip()
        if not report:
            raise RuntimeError("Gemini boş yanıt döndürdü.")
        report_file = output_path("gemini_raw", run_date, "md")
        header = (
            "# Gemini Free-Tier OSINT Source Discovery\n\n"
            f"- Çalıştırma tarihi: {run_date}\n"
            f"- Araştırma penceresi: {start_date} – {end_date} (dahil)\n"
            f"- Model: `{model}`\n"
            f"- Aday sayısı: {len(inspected)}\n"
            f"- Kaynak keşif altyapısı: GDELT DOC 2.0 API\n\n"
            "> **Yöntem sınırı:** Bu çıktı GDELT indeksindeki haber adaylarının otomatik keşfi ve Gemini ile ön sınıflandırılmasıdır. Deep Research değildir. GDELT tüm resmî belgeleri veya haberleri kapsamaz. Otomatik HTTP sayfa kontrolü, kaynağın iddialarının doğruluğunu kanıtlamaz. Antigravity her seçili orijinal kaynağı ayrıca açıp incelemelidir.\n\n---\n\n"
        )
        report_file.write_text(header + report + "\n", encoding="utf-8")
        logging.info("Gemini raporu kaydedildi: %s", report_file)
        logging.info("İşlem tamamlandı. Antigravity'nin bağımsız kaynak doğrulaması henüz yapılmadı.")
        return 0
    except Exception as exc:
        log_exception_redacted(logging.getLogger(__name__), f"Gemini analiz çağrısı başarısız: {exc}", exc, secrets=[api_key])
        return 4


if __name__ == "__main__":
    raise SystemExit(main())
