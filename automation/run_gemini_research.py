"""Thin CLI wrapper for Gemini OSINT collection & analysis (legacy Markdown + structured mode).

Default argument-free execution (`python run_gemini_research.py`) preserves the
scheduled legacy Markdown discovery report untouched. Passing `--structured`
routes Gemini through the same shared research validation, candidate-ID locking,
and zero-discard accounting engine as Mistral.
"""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import sys
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

try:
    from google import genai
except ImportError:  # pragma: no cover - verified explicitly by missing-SDK subprocess tests
    genai = None  # type: ignore[assignment]

AUTOMATION_DIR = Path(__file__).resolve().parent
if str(AUTOMATION_DIR) not in sys.path:
    sys.path.insert(0, str(AUTOMATION_DIR))

from osint_agent import (  # noqa: E402
    ConfigValidationError,
    ProjectSettings,
    allocate_output_path,
    assign_candidate_ids,
    build_gemini_http_options,
    collect_gdelt_categories,
    collect_gdelt_query,
    compute_date_window,
    configure_logging,
    inspect_page_metadata,
    load_env_secret,
    load_queries_config,
    load_settings,
    log_exception_redacted,
    normalize_url_for_comparison,
    validate_all_configs,
    walk_jsonld,
)
from osint_agent.export import (  # noqa: E402
    allocate_batch_dir,
    export_dry_run_json,
    render_consolidated_markdown,
    render_gemini_legacy_markdown,
    write_json_atomic,
    write_text_atomic,
)
from osint_agent.pipeline import (  # noqa: E402
    build_checkpoint_payload,
    build_dry_run_plan,
    build_legacy_prompt,
    enrich_candidates,
    execute_batched_structured_pipeline,
    extract_checkpoint_context,
    select_stratified_sample,
    slugify_model,
)
from osint_agent.providers.base import ProviderRequest  # noqa: E402
from osint_agent.providers.gemini import GeminiProvider  # noqa: E402

_BASE_SETTINGS = load_settings(AUTOMATION_DIR)
ROOT = _BASE_SETTINGS.root_dir
INBOX_DIR = _BASE_SETTINGS.gemini_inbox_dir
PROMPT_FILE = _BASE_SETTINGS.prompt_file
LOG_DIR = _BASE_SETTINGS.log_dir
ENV_FILE = _BASE_SETTINGS.env_file
CONFIG_DIR = _BASE_SETTINGS.config_dir
TZ = _BASE_SETTINGS.tz
MODEL_DEFAULT = _BASE_SETTINGS.gemini_model_default
BATCH_SIZE_DEFAULT = _BASE_SETTINGS.mistral_batch_size_default
MAX_TOKENS_DEFAULT = _BASE_SETTINGS.mistral_max_tokens_default
GDELT_URL = _BASE_SETTINGS.gdelt_url
USER_AGENT = _BASE_SETTINGS.user_agent
MAX_PER_QUERY = _BASE_SETTINGS.gdelt_max_per_query
MAX_UNIQUE_CANDIDATES = _BASE_SETTINGS.max_unique_candidates
MAX_PAGES_TO_INSPECT = _BASE_SETTINGS.max_pages_to_inspect
PAGE_TEXT_LIMIT = _BASE_SETTINGS.page_text_limit
SEARCHES = list(load_queries_config(CONFIG_DIR))


def _runtime_settings() -> ProjectSettings:
    base = load_settings(AUTOMATION_DIR)
    return replace(
        base,
        root_dir=ROOT,
        automation_dir=AUTOMATION_DIR,
        config_dir=CONFIG_DIR,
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


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Gemini OSINT source discovery, checkpoint consumer & structured analyzer")
    parser.add_argument(
        "--input-json",
        type=Path,
        default=None,
        help="Optional previously collected GDELT candidate JSON to analyze without re-querying GDELT",
    )
    parser.add_argument("--structured", action="store_true", help="Run Gemini through shared JSON validation & accounting engine")
    parser.add_argument("--dry-run", action="store_true", help="Compute Gemini structured batch/cost plan offline (zero API calls)")
    parser.add_argument("--replay-json", type=Path, default=None, help="Replay a saved Gemini structured JSON through shared validation (zero API calls)")
    parser.add_argument("--model", type=str, default=os.getenv("GEMINI_MODEL", MODEL_DEFAULT), help="Gemini model ID")
    parser.add_argument("--sample-size", type=int, default=0, help="Process only a deterministic sample of N candidates (0 = all)")
    parser.add_argument("--batch-size", type=int, default=BATCH_SIZE_DEFAULT, help="Candidates per batch in structured mode")
    parser.add_argument("--max-tokens", type=int, default=MAX_TOKENS_DEFAULT, help="Max output tokens per batch in structured mode")
    parser.add_argument("--max-total-cost", type=float, default=None, help="Cumulative cost ceiling in USD (defaults to pricing.json)")
    parser.add_argument("--allow-unknown-pricing", action="store_true", help="Explicitly allow structured Gemini execution when pricing.json has no verified rate")
    parser.add_argument("--stop-on-critical-provenance", action="store_true", help="Halt remaining structured batches on malformed JSON or URL/candidate_id provenance failure")
    return parser.parse_args(argv)


def build_model_prompt(template: str, candidates: list[dict[str, Any]], start_date: str, end_date: str, run_date: str) -> str:
    return build_legacy_prompt(
        template,
        candidates,
        start_date,
        end_date,
        run_date,
        is_sample=False,
        include_normalized_url=True,
    )


def _run_structured_mode(
    *,
    args: argparse.Namespace,
    cfg: ProjectSettings,
    template: str,
    selected: list[dict[str, Any]],
    total_pool_count: int,
    is_sample: bool,
    start_date: str,
    end_date: str,
    run_date: str,
    input_label: str,
    coverage_gaps: list[dict[str, Any]],
    model: str,
    api_key: str,
    guardrails_cfg: Any,
    pricing_map: dict[str, tuple[float, float]],
    max_total_cost: float,
) -> int:
    model_slug = slugify_model(model)
    scope_tag = "sample" if is_sample else "full"
    prefix_base = f"gemini_{model_slug}_{scope_tag}"

    provider = GeminiProvider(
        api_key=api_key,
        settings=cfg,
        pricing_map=pricing_map,
        genai_module=genai,
        allow_env_lookup=False,
    )

    if args.dry_run:
        plan = build_dry_run_plan(
            template=template,
            selected=selected,
            start_date=start_date,
            end_date=end_date,
            run_date=run_date,
            model=model,
            batch_size=args.batch_size,
            max_tokens=args.max_tokens,
            max_total_cost=max_total_cost,
            input_label=input_label,
            provider=provider,
            provider_name="gemini",
            pricing_map=pricing_map,
            allow_unknown_pricing=args.allow_unknown_pricing,
        )
        dryrun_out = export_dry_run_json(INBOX_DIR, f"{prefix_base}_dryrun", run_date, plan, TZ)
        logging.info(
            "GEMINI_DRY_RUN_READY: candidates=%d batches=%d cost_status=%s within_ceiling=%s file=%s",
            plan["total_candidates"],
            plan["planned_batches"],
            plan["cost_status"],
            plan["all_batches_fit_within_ceiling"],
            dryrun_out,
        )
        return 0 if plan["all_batches_fit_within_ceiling"] else 5

    if args.replay_json is not None:
        if not args.replay_json.exists():
            logging.error("Replay JSON dosyası bulunamadı: %s", args.replay_json)
            return 2
        saved_raw_content = args.replay_json.read_text(encoding="utf-8")
        replay_prefix = f"{prefix_base}_local_validation"
        batch_dir = allocate_batch_dir(INBOX_DIR, replay_prefix, run_date, TZ)

        def replay_completion(_m: list[dict[str, str]], b_idx: int, _b_cands: list[dict[str, Any]]) -> tuple[int, dict[str, Any], str]:
            if b_idx != 1:
                return 400, {}, "Replay only supports matching batch size covering saved JSON"
            return (
                200,
                {
                    "model": model,
                    "choices": [{"finish_reason": "stop", "message": {"content": saved_raw_content}}],
                    "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                },
                "",
            )

        effective_batch_size = max(len(selected), args.batch_size)
        is_legacy_replay = '"candidate_id"' not in saved_raw_content
        consolidated, audit, exit_code = execute_batched_structured_pipeline(
            template=template,
            selected=selected,
            start_date=start_date,
            end_date=end_date,
            run_date=run_date,
            model=model,
            batch_size=effective_batch_size,
            max_tokens=args.max_tokens,
            max_total_cost=max_total_cost,
            batch_dir=batch_dir,
            completion_fn=replay_completion,
            mode_label="Gemini Local Replay Validation (0 API call)",
            input_label=f"{input_label} | replay={args.replay_json}",
            total_pool_count=total_pool_count,
            is_sample=is_sample,
            allow_legacy_url_lookup=is_legacy_replay,
            provider_name="gemini",
            pricing_map=pricing_map,
            is_offline_replay=True,
            coverage_gaps=coverage_gaps,
            guardrails=guardrails_cfg,
            schema_version="gemini_osint_v3_candidate_id",
        )
        out_json = output_path(replay_prefix, run_date, "json")
        out_audit = output_path(f"{replay_prefix}_audit", run_date, "json")
        out_md = output_path(replay_prefix, run_date, "md")
        write_json_atomic(out_json, consolidated)
        write_json_atomic(out_audit, audit)
        write_text_atomic(out_md, render_consolidated_markdown(consolidated, audit))
        logging.info("GEMINI_REPLAY_DONE: accounting=%s files=(%s, %s, %s)", consolidated["accounting"]["accounting_check_passed"], out_json, out_audit, out_md)
        return exit_code

    batch_dir = allocate_batch_dir(INBOX_DIR, prefix_base, run_date, TZ)
    consolidated, audit, exit_code = execute_batched_structured_pipeline(
        template=template,
        selected=selected,
        start_date=start_date,
        end_date=end_date,
        run_date=run_date,
        model=model,
        batch_size=args.batch_size,
        max_tokens=args.max_tokens,
        max_total_cost=max_total_cost,
        batch_dir=batch_dir,
        provider=provider,
        mode_label="Gemini Structured Safeguarded Run",
        input_label=input_label,
        total_pool_count=total_pool_count,
        is_sample=is_sample,
        stop_on_critical_provenance=args.stop_on_critical_provenance,
        pricing_map=pricing_map,
        allow_unknown_pricing=args.allow_unknown_pricing,
        coverage_gaps=coverage_gaps,
        guardrails=guardrails_cfg,
        schema_version="gemini_osint_v3_candidate_id",
    )
    if exit_code == 4 and not audit.get("total_batches_executed") and "connection_error" in consolidated["meta"]["halt_reason"]:
        shutil.rmtree(batch_dir, ignore_errors=True)
        return 4

    out_json = output_path(f"{prefix_base}_structured", run_date, "json")
    out_audit = output_path(f"{prefix_base}_audit", run_date, "json")
    out_md = output_path(f"{prefix_base}_raw", run_date, "md")
    consolidated["meta"]["structured_json_file"] = str(out_json)
    consolidated["meta"]["audit_file"] = str(out_audit)
    consolidated["meta"]["report_file"] = str(out_md)
    write_json_atomic(out_json, consolidated)
    write_json_atomic(out_audit, audit)
    write_text_atomic(out_md, render_consolidated_markdown(consolidated, audit))
    logging.info(
        "GEMINI_STRUCTURED_COMPLETE: accounting=%s validated=%d rejected=%d unprocessed=%d files=(%s, %s, %s)",
        consolidated["accounting"]["accounting_check_passed"],
        consolidated["accounting"]["validated_count"],
        consolidated["accounting"]["rejected_or_incomplete_count"],
        consolidated["accounting"]["unprocessed_count"],
        out_json,
        out_audit,
        out_md,
    )
    return exit_code


def main(argv: list[str] | None = None) -> int:
    if argv is not None:
        args = parse_args(argv)
    elif sys.argv and Path(sys.argv[0]).name == Path(__file__).name:
        args = parse_args(sys.argv[1:])
    else:
        args = parse_args([])

    cfg = _runtime_settings()
    _, redactor = setup_logging()

    try:
        active_searches, guardrails_cfg, pricing_cfg = validate_all_configs(cfg.config_dir)
    except ConfigValidationError as exc:
        logging.error("Yapılandırma doğrulama hatası: %s", exc)
        return 2

    pricing_map = dict(pricing_cfg.model_pricing_per_m)
    max_total_cost = float(args.max_total_cost) if args.max_total_cost is not None else pricing_cfg.default_max_total_cost_usd
    is_offline_action = bool(args.dry_run or args.replay_json is not None)

    api_key = ""
    if not is_offline_action:
        api_key = load_env_secret("GEMINI_API_KEY", env_file=cfg.env_file, load_dotenv_fn=load_dotenv)
        if api_key:
            redactor.add_secret(api_key)
        if not api_key:
            logging.error("GEMINI_API_KEY bulunamadı. automation/.env dosyasını kontrol edin.")
            return 2

    if not cfg.prompt_file.exists():
        logging.error("Prompt dosyası bulunamadı: %s", cfg.prompt_file)
        return 2

    cfg.gemini_inbox_dir.mkdir(parents=True, exist_ok=True)
    INBOX_DIR.mkdir(parents=True, exist_ok=True)
    template = cfg.prompt_file.read_text(encoding="utf-8")
    model = (args.model or MODEL_DEFAULT).strip() or MODEL_DEFAULT

    coverage_gaps: list[dict[str, Any]] = []
    explicit_sample_mode: bool | None = None
    total_pool_count = 0
    input_label = "live_gdelt"

    if args.input_json is not None:
        if not args.input_json.exists():
            logging.error("Girdi JSON dosyası bulunamadı: %s", args.input_json)
            return 2
        try:
            ctx = extract_checkpoint_context(args.input_json, TZ)
        except Exception as exc:
            logging.error("Girdi JSON okunamadı (%s): %s", args.input_json, exc)
            return 2
        inspected = ctx["candidates"]
        if not inspected:
            logging.error("Girdi JSON içinde işlenecek aday bulunamadı.")
            return 3
        run_date = ctx["run_date"]
        start_date = ctx["start_date"]
        end_date = ctx["end_date"]
        total_pool_count = ctx["total_pool_count"]
        explicit_sample_mode = ctx["explicit_sample_mode"]
        coverage_gaps = list(ctx["coverage_gaps"])
        input_label = str(args.input_json)
        logging.info("Önceden toplanan JSON yükleniyor (GDELT atlandı): %s (%d aday)", args.input_json, len(inspected))
    else:
        if is_offline_action:
            logging.error("--dry-run ve --replay-json yerel --input-json gerektirir.")
            return 2

        start_utc, end_utc, start_date, end_date = date_window()
        run_date = end_date
        searches_to_run = SEARCHES if len(SEARCHES) != len(active_searches) or SEARCHES != list(active_searches) else list(active_searches)

        logging.info("Ücretsiz kaynak keşif akışı başlatılıyor. Model: %s", model)
        logging.info("Araştırma dönemi: %s – %s (Türkiye takvim günleri)", start_date, end_date)
        logging.info("1/3: GDELT üzerinden çok dilli haber adayları aranıyor.")

        collection = collect_gdelt_categories(
            searches_to_run,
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

        coverage_gaps = list(collection.coverage_gaps)
        inspect_limit = min(cfg.max_pages_to_inspect, len(candidates))
        logging.info("2/3: İlk %d aday sayfası otomatik olarak kontrol ediliyor.", inspect_limit)
        inspected = enrich_candidates(
            candidates,
            settings=cfg,
            max_pages=cfg.max_pages_to_inspect,
            inspect_fn=inspect_page,
            sleep_fn=lambda secs: time.sleep(secs),
        )

        checkpoint_payload = build_checkpoint_payload(
            candidates=inspected,
            collection=collection,
            run_date=run_date,
            start_date=start_date,
            end_date=end_date,
            settings=cfg,
            sample_mode=False,
        )
        candidates_file = output_path("gdelt_candidates", run_date, "json")
        try:
            write_json_atomic(candidates_file, checkpoint_payload)
        except Exception as exc:
            log_exception_redacted(logging.getLogger(__name__), f"Ham aday checkpoint dosyası yazılamadı; Gemini çağrılmadı: {exc}", exc, secrets=[api_key])
            return 4
        logging.info("Ham aday envanteri kaydedildi: %s", candidates_file)
        total_pool_count = len(inspected)
        explicit_sample_mode = False
        input_label = str(candidates_file)

    inspected = assign_candidate_ids(inspected)
    if args.sample_size > 0 and args.sample_size < len(inspected):
        is_sample = True
        selected = select_stratified_sample(inspected, args.sample_size)
    else:
        is_sample = bool(explicit_sample_mode) if explicit_sample_mode is not None else False
        selected = inspected

    if args.structured or args.dry_run or args.replay_json is not None:
        return _run_structured_mode(
            args=args,
            cfg=cfg,
            template=template,
            selected=selected,
            total_pool_count=total_pool_count or len(inspected),
            is_sample=is_sample,
            start_date=start_date,
            end_date=end_date,
            run_date=run_date,
            input_label=input_label,
            coverage_gaps=coverage_gaps,
            model=model,
            api_key=api_key,
            guardrails_cfg=guardrails_cfg,
            pricing_map=pricing_map,
            max_total_cost=max_total_cost,
        )

    logging.info("3/3: Gemini Free Tier modeli adayları tez odağına göre sınıflandırıyor.")
    prompt = build_model_prompt(template, selected, start_date, end_date, run_date)
    provider = GeminiProvider(
        api_key=api_key,
        settings=cfg,
        pricing_map=pricing_map,
        genai_module=genai,
        allow_env_lookup=False,
    )
    resp = provider.complete(
        ProviderRequest(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=args.max_tokens,
            structured=False,
        )
    )
    if not resp.ok:
        exc_obj = resp.raw_metadata.get("exception")
        if isinstance(exc_obj, BaseException):
            log_exception_redacted(
                logging.getLogger(__name__),
                f"Gemini analiz çağrısı başarısız: {exc_obj}",
                exc_obj,
                secrets=[api_key],
            )
        else:
            logging.error("Gemini analiz çağrısı başarısız: %s", resp.error)
        return 4

    report_file = output_path("gemini_raw", run_date, "md")
    full_report = render_gemini_legacy_markdown(
        resp.raw_text,
        run_date=run_date,
        start_date=start_date,
        end_date=end_date,
        model=model,
        candidate_count=len(selected),
    )
    write_text_atomic(report_file, full_report)
    logging.info("Gemini raporu kaydedildi: %s", report_file)
    logging.info("İşlem tamamlandı. Antigravity'nin bağımsız kaynak doğrulaması henüz yapılmadı.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
