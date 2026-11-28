"""Standalone, LLM-free CLI for GDELT candidate collection and page metadata enrichment.

Operates completely independently of Gemini and Mistral SDKs or API keys.
"""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import replace
from pathlib import Path

AUTOMATION_DIR = Path(__file__).resolve().parent
if str(AUTOMATION_DIR) not in sys.path:
    sys.path.insert(0, str(AUTOMATION_DIR))

from osint_agent import ConfigValidationError, allocate_output_path, configure_logging, load_settings  # noqa: E402
from osint_agent.pipeline import (  # noqa: E402
    enrich_candidates,
    load_checkpoint_candidates,
    run_collection_stage,
    write_json_atomic,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="LLM-independent Baltic OSINT GDELT collector and page metadata enricher"
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Directory to write checkpoint JSON (default: 02_Raw_Data/Gemini_Inbox)",
    )
    parser.add_argument(
        "--prefix",
        type=str,
        default="gdelt_candidates",
        help="Checkpoint filename prefix (default: gdelt_candidates)",
    )
    parser.add_argument(
        "--skip-page-inspection",
        action="store_true",
        help="Collect GDELT records without fetching individual HTML pages",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=None,
        help="Override maximum candidate pages to inspect during enrichment",
    )
    parser.add_argument(
        "--enrich-json",
        type=Path,
        default=None,
        help="Enrich an existing collected candidate JSON without querying GDELT",
    )
    parser.add_argument(
        "--config-dir",
        type=Path,
        default=None,
        help="Optional override directory for queries.json configuration",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    settings = load_settings(AUTOMATION_DIR)
    if args.config_dir is not None:
        settings = replace(settings, config_dir=args.config_dir)

    configure_logging(settings.log_dir, "collect_osint", settings.tz, force=True)

    if args.enrich_json is not None:
        if not args.enrich_json.exists():
            logging.error("Zenginleştirilecek JSON bulunamadı: %s", args.enrich_json)
            return 2
        try:
            raw_payload, loaded_cands = load_checkpoint_candidates(args.enrich_json)
        except Exception as exc:
            logging.error("Girdi JSON yüklenemedi (%s): %s", args.enrich_json, exc)
            return 2
        if not loaded_cands:
            logging.error("Zenginleştirilecek aday kaydı bulunamadı.")
            return 3

        enriched = enrich_candidates(loaded_cands, settings=settings, max_pages=args.max_pages)
        out_payload = dict(raw_payload)
        out_payload["candidates"] = enriched
        out_payload["total_pool_count"] = len(enriched)
        run_date = str(raw_payload.get("run_date") or settings.tz.key)
        if not str(raw_payload.get("run_date") or "").strip():
            from osint_agent import compute_date_window

            _, _, _, run_date = compute_date_window(settings.tz)
        dest_dir = args.output_dir or args.enrich_json.parent
        dest = allocate_output_path(dest_dir, f"{args.prefix}_enriched", run_date, "json", tz=settings.tz)
        try:
            write_json_atomic(dest, out_payload)
        except Exception as exc:
            logging.error("Zenginleştirilmiş checkpoint yazılamadı: %s", exc)
            return 4
        logging.info("Zenginleştirilmiş checkpoint kaydedildi: %s (%d aday)", dest, len(enriched))
        return 0

    try:
        outcome = run_collection_stage(
            settings=settings,
            output_dir=args.output_dir,
            output_prefix=args.prefix,
            inspect_pages=not args.skip_page_inspection,
            max_pages=args.max_pages,
            write_checkpoint=True,
        )
    except ConfigValidationError as exc:
        logging.error("Yapılandırma doğrulama hatası: %s", exc)
        return 2
    except Exception as exc:
        logging.error("Ham veri checkpoint yazma/toplama hatası: %s", exc)
        return 4

    if not outcome.candidates:
        if outcome.collection.all_queries_failed:
            logging.error("Tüm GDELT sorguları başarısız oldu (%d kapsam boşluğu).", len(outcome.collection.coverage_gaps))
        else:
            logging.error("GDELT sorguları sıfır aday döndürdü.")
        return 3

    logging.info(
        "COLLECTION_COMPLETE: unique=%d duplicates=%d gaps=%d file=%s",
        len(outcome.candidates),
        outcome.collection.duplicate_count,
        len(outcome.collection.coverage_gaps),
        outcome.checkpoint_path,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
