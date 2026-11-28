"""Thin CLI wrapper for the safeguarded Mistral OSINT analysis workflow.

Delegates HTTP completion to `osint_agent.providers.mistral`, validation and
accounting to `osint_agent.validation`, batch execution to
`osint_agent.pipeline.analyze`, and atomic reporting to `osint_agent.export`.
All Phase 0–2 symbols, CLI flags, and exit codes remain backward compatible.
"""

from __future__ import annotations

import argparse
import json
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

AUTOMATION_DIR = Path(__file__).resolve().parent
if str(AUTOMATION_DIR) not in sys.path:
    sys.path.insert(0, str(AUTOMATION_DIR))

from osint_agent import (  # noqa: E402
    CandidateRecord,
    ConfigValidationError,
    ExecutionLockError,
    PaidExecutionLock,
    ProjectSettings,
    WeeklyBudgetLedger,
    allocate_output_path,
    assign_candidate_ids,
    build_mistral_production_profile,
    collect_gdelt_categories,
    collect_gdelt_query,
    compute_date_window,
    configure_logging,
    inspect_page_metadata,
    load_env_secret,
    load_pricing_config,
    load_settings,
    normalize_url_for_comparison,
    redact_text,
    resolve_budget_state_dir,
    validate_all_configs,
    walk_jsonld,
)
from osint_agent.export import (  # noqa: E402
    allocate_batch_dir as _export_allocate_batch_dir,
    render_consolidated_markdown,
    render_mistral_legacy_markdown,
    write_json_atomic,
    write_text_atomic,
)
from osint_agent.pipeline import (  # noqa: E402
    build_candidate_payload,
    build_dry_run_plan as _pipeline_build_dry_run_plan,
    build_legacy_prompt,
    build_structured_messages,
    chunk_candidates,
    enrich_candidates,
    execute_batched_structured_pipeline as _pipeline_execute_structured,
    extract_checkpoint_context,
    run_offline_replay_pipeline,
    run_self_test_suite,
    select_stratified_sample,
    slugify_model,
)
from osint_agent.pipeline.collect import build_checkpoint_payload  # noqa: E402
from osint_agent.providers.base import ProviderRequest, calculate_cost_usd, calculate_worst_case_cost_usd  # noqa: E402
from osint_agent.providers.mistral import MistralProvider  # noqa: E402
from osint_agent.validation import (  # noqa: E402
    audit_urls,
    build_input_snapshot,
    build_url_lookup,
    check_access_narrative_consistency,
    check_geographic_grounding,
    compute_accounting_summary,
    evaluate_thesis_relevance_guardrail,
    expected_page_access_verification_status,
    infer_thesis_relevance_tier,
    is_official_source_domain,
    lock_and_validate_record,
    make_non_valid_entry,
    normalize_space,
    synthesize_consolidated_output,
    validate_structured_batch,
)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

_BASE_SETTINGS = load_settings(AUTOMATION_DIR)
ROOT = _BASE_SETTINGS.root_dir
MISTRAL_INBOX_DIR = _BASE_SETTINGS.mistral_inbox_dir
PROMPT_FILE = _BASE_SETTINGS.prompt_file
LOG_DIR = _BASE_SETTINGS.log_dir
ENV_FILE = _BASE_SETTINGS.env_file
CONFIG_DIR = _BASE_SETTINGS.config_dir

_QUERIES_CFG, _GUARDRAILS_CFG, _PRICING_CFG = validate_all_configs(CONFIG_DIR)

TZ = _BASE_SETTINGS.tz
MISTRAL_ENDPOINT = _BASE_SETTINGS.mistral_endpoint
MODEL_DEFAULT = _BASE_SETTINGS.mistral_model_default
BATCH_SIZE_DEFAULT = _BASE_SETTINGS.mistral_batch_size_default
MAX_TOKENS_DEFAULT = _BASE_SETTINGS.mistral_max_tokens_default
MAX_TOTAL_COST_DEFAULT = _PRICING_CFG.default_max_total_cost_usd
GDELT_URL = _BASE_SETTINGS.gdelt_url
USER_AGENT = _BASE_SETTINGS.user_agent

MAX_PER_QUERY = _BASE_SETTINGS.gdelt_max_per_query
MAX_UNIQUE_CANDIDATES = _BASE_SETTINGS.max_unique_candidates
MAX_PAGES_TO_INSPECT = _BASE_SETTINGS.max_pages_to_inspect
PAGE_TEXT_LIMIT = _BASE_SETTINGS.page_text_limit

FACTUAL_CLAIM_VERIFICATION_DEFAULT = _GUARDRAILS_CFG.factual_claim_verification_default
MODEL_PRICING_PER_M: dict[str, tuple[float, float]] = dict(_PRICING_CFG.model_pricing_per_m)

ALLOWED_SOURCE_TYPES = set(_GUARDRAILS_CFG.allowed_source_types)
ALLOWED_PAGE_ACCESS_STATUSES = set(_GUARDRAILS_CFG.allowed_page_access_statuses)
ALLOWED_RELEVANCE_TIERS = set(_GUARDRAILS_CFG.allowed_relevance_tiers)
RELEVANCE_TIER_LABELS_TR = dict(_GUARDRAILS_CFG.relevance_tier_labels_tr)
REQUIRED_SUBSTANTIVE_FIELDS = _GUARDRAILS_CFG.required_substantive_fields
REQUIRED_SUBSTANTIVE_FIELDS_LEGACY = _GUARDRAILS_CFG.required_substantive_fields_legacy
REQUIRED_TOP_FIELDS = _GUARDRAILS_CFG.required_top_fields
KNOWN_NON_OFFICIAL_DOMAINS = set(_GUARDRAILS_CFG.known_non_official_domains)

OFFICIAL_INSTITUTION_DOMAIN_RE = _GUARDRAILS_CFG.official_institution_domain_re
ESTONIA_LATVIA_EVIDENCE_RE = _GUARDRAILS_CFG.estonia_latvia_evidence_re
DERUSSIFICATION_POLICY_EVIDENCE_RE = _GUARDRAILS_CFG.derussification_policy_evidence_re
COMPARATIVE_CONTEXT_EVIDENCE_RE = _GUARDRAILS_CFG.comparative_context_evidence_re
INACCESSIBLE_CLAIM_RE = _GUARDRAILS_CFG.inaccessible_claim_re

SEARCHES = list(_QUERIES_CFG)

__all__ = [
    "ALLOWED_PAGE_ACCESS_STATUSES",
    "ALLOWED_RELEVANCE_TIERS",
    "ALLOWED_SOURCE_TYPES",
    "BATCH_SIZE_DEFAULT",
    "CONFIG_DIR",
    "CandidateRecord",
    "COMPARATIVE_CONTEXT_EVIDENCE_RE",
    "DERUSSIFICATION_POLICY_EVIDENCE_RE",
    "ENV_FILE",
    "ESTONIA_LATVIA_EVIDENCE_RE",
    "FACTUAL_CLAIM_VERIFICATION_DEFAULT",
    "GDELT_URL",
    "INACCESSIBLE_CLAIM_RE",
    "KNOWN_NON_OFFICIAL_DOMAINS",
    "LOG_DIR",
    "MAX_PAGES_TO_INSPECT",
    "MAX_PER_QUERY",
    "MAX_TOKENS_DEFAULT",
    "MAX_TOTAL_COST_DEFAULT",
    "MAX_UNIQUE_CANDIDATES",
    "MISTRAL_ENDPOINT",
    "MISTRAL_INBOX_DIR",
    "MODEL_DEFAULT",
    "MODEL_PRICING_PER_M",
    "OFFICIAL_INSTITUTION_DOMAIN_RE",
    "PAGE_TEXT_LIMIT",
    "PROMPT_FILE",
    "RELEVANCE_TIER_LABELS_TR",
    "REQUIRED_SUBSTANTIVE_FIELDS",
    "REQUIRED_SUBSTANTIVE_FIELDS_LEGACY",
    "REQUIRED_TOP_FIELDS",
    "ROOT",
    "SEARCHES",
    "TZ",
    "USER_AGENT",
    "allocate_batch_dir",
    "assign_candidate_ids",
    "audit_urls",
    "build_candidate_payload",
    "build_dry_run_plan",
    "build_input_snapshot",
    "build_model_prompt",
    "build_structured_messages",
    "build_url_lookup",
    "check_access_narrative_consistency",
    "check_geographic_grounding",
    "chunk_candidates",
    "compute_accounting_summary",
    "date_window",
    "estimate_cost_usd",
    "estimate_worst_case_cost_usd",
    "evaluate_thesis_relevance_guardrail",
    "execute_batched_structured_pipeline",
    "expected_page_access_verification_status",
    "gdelt_search",
    "infer_thesis_relevance_tier",
    "inspect_page",
    "is_official_source_domain",
    "load_candidates_from_json",
    "load_candidates_with_metadata",
    "lock_and_validate_record",
    "main",
    "make_non_valid_entry",
    "normalize_space",
    "normalize_url",
    "output_path",
    "parse_args",
    "redact",
    "render_consolidated_markdown",
    "run_mistral_completion",
    "run_self_test",
    "select_stratified_sample",
    "setup_logging",
    "slugify_model",
    "synthesize_consolidated_output",
    "validate_structured_batch",
    "walk_jsonld",
]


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
        mistral_inbox_dir=MISTRAL_INBOX_DIR,
        tz=TZ,
        mistral_endpoint=MISTRAL_ENDPOINT,
        gdelt_url=GDELT_URL,
        user_agent=USER_AGENT,
        gdelt_max_per_query=MAX_PER_QUERY,
        max_unique_candidates=MAX_UNIQUE_CANDIDATES,
        max_pages_to_inspect=MAX_PAGES_TO_INSPECT,
        page_text_limit=PAGE_TEXT_LIMIT,
    )


def redact(text: str, secret: str = "") -> str:
    return redact_text(text, [secret] if secret else ())


def normalize_url(url: str) -> str:
    return normalize_url_for_comparison(url)


def setup_logging(mode_tag: str = "run", secrets: tuple[str, ...] = ()) -> Path:
    log_file, _redactor = configure_logging(LOG_DIR, f"mistral_{mode_tag}", TZ, secrets=secrets, force=True)
    return log_file


def _register_log_secret(secret: str) -> None:
    if not secret:
        return
    for flt in logging.getLogger().filters:
        if hasattr(flt, "add_secret"):
            flt.add_secret(secret)


def output_path(prefix: str, run_date: str, suffix: str) -> Path:
    return allocate_output_path(MISTRAL_INBOX_DIR, prefix, run_date, suffix, tz=TZ)


def allocate_batch_dir(prefix: str, run_date: str) -> Path:
    return _export_allocate_batch_dir(MISTRAL_INBOX_DIR, prefix, run_date, TZ)


def date_window() -> tuple[datetime, datetime, str, str]:
    return compute_date_window(TZ)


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


def build_model_prompt(
    template: str,
    candidates: list[dict[str, Any]],
    start_date: str,
    end_date: str,
    run_date: str,
    is_sample: bool,
) -> str:
    return build_legacy_prompt(template, candidates, start_date, end_date, run_date, is_sample=is_sample, include_normalized_url=False)


def estimate_cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float | None:
    return calculate_cost_usd(model, prompt_tokens, completion_tokens, MODEL_PRICING_PER_M)


def estimate_worst_case_cost_usd(model: str, messages: list[dict[str, str]], max_tokens: int) -> tuple[int, float | None]:
    return calculate_worst_case_cost_usd(model, messages, max_tokens, MODEL_PRICING_PER_M)


def run_mistral_completion(
    api_key: str,
    model: str,
    messages: list[dict[str, str]],
    max_tokens: int,
    structured: bool,
) -> tuple[int, dict[str, Any], str]:
    """Delegate a single Mistral request (zero retries) to MistralProvider."""
    provider = MistralProvider(
        api_key=api_key,
        settings=_runtime_settings(),
        endpoint=MISTRAL_ENDPOINT,
        pricing_map=MODEL_PRICING_PER_M,
        allow_env_lookup=False,
    )
    return provider.complete_legacy_tuple(
        model=model,
        messages=messages,
        max_tokens=max_tokens,
        structured=structured,
    )


def load_candidates_with_metadata(
    json_path: Path,
) -> tuple[str, str, str, list[dict[str, Any]], int, bool | None]:
    ctx = extract_checkpoint_context(json_path, TZ)
    return (
        ctx["run_date"],
        ctx["start_date"],
        ctx["end_date"],
        ctx["candidates"],
        ctx["total_pool_count"],
        ctx["explicit_sample_mode"],
    )


def load_candidates_from_json(json_path: Path) -> tuple[str, str, str, list[dict[str, Any]], int]:
    run_date, start_date, end_date, candidates, total_pool_count, _ = load_candidates_with_metadata(json_path)
    return run_date, start_date, end_date, candidates, total_pool_count


def execute_batched_structured_pipeline(*args: Any, **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any], int]:
    kwargs.setdefault("provider_name", "mistral")
    kwargs.setdefault("pricing_map", MODEL_PRICING_PER_M)
    kwargs.setdefault("guardrails", _GUARDRAILS_CFG)
    kwargs.setdefault("schema_version", "mistral_osint_v3_candidate_id")
    return _pipeline_execute_structured(*args, **kwargs)


def build_dry_run_plan(*args: Any, **kwargs: Any) -> dict[str, Any]:
    kwargs.setdefault("provider_name", "mistral")
    kwargs.setdefault("pricing_map", MODEL_PRICING_PER_M)
    return _pipeline_build_dry_run_plan(*args, **kwargs)


def run_self_test(template: str) -> int:
    return run_self_test_suite(template, settings=_runtime_settings())


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Isolated Mistral OSINT source discovery & safeguarded batch workflow")
    parser.add_argument("--input-json", type=Path, help="Existing GDELT candidates JSON file to reuse")
    parser.add_argument("--sample-size", type=int, default=0, help="Process only a deterministic sample of N candidates (0 = all)")
    parser.add_argument("--model", type=str, default=os.getenv("MISTRAL_MODEL", MODEL_DEFAULT), help="Mistral model ID")
    parser.add_argument("--live-gdelt", action="store_true", help="Fetch fresh GDELT candidates instead of --input-json")
    parser.add_argument("--batch-size", type=int, default=BATCH_SIZE_DEFAULT, help="Candidates per Mistral batch (default 6; recommended 5-8)")
    parser.add_argument("--max-tokens", type=int, default=MAX_TOKENS_DEFAULT, help="Max completion tokens per batch")
    parser.add_argument("--structured", action="store_true", help="Use strict JSON structured output + deterministic safeguards")
    parser.add_argument("--max-total-cost", type=float, default=MAX_TOTAL_COST_DEFAULT, help="Maximum cumulative worst-case USD cost ceiling (default 0.10)")
    parser.add_argument("--max-est-cost", type=float, default=None, help="Deprecated alias capping --max-total-cost if smaller")
    parser.add_argument("--allow-unknown-pricing", action="store_true", help="Explicitly approve paid run when pricing.json lacks model rates (does NOT guarantee free-tier usage)")
    parser.add_argument("--self-test", action="store_true", help="Run offline adversarial unit tests with zero API calls")
    parser.add_argument("--replay-json", type=Path, help="Replay a saved Mistral structured JSON locally with zero API calls")
    parser.add_argument("--dry-run", action="store_true", help="Compute batch layout and worst-case cost ceiling locally with zero API calls")
    parser.add_argument("--stop-on-critical-provenance", action="store_true", help="Halt remaining batches immediately if malformed JSON or URL provenance failure occurs")
    parser.add_argument("--print-production-profile", action="store_true", help="Print canonical Mistral-only operational production profile JSON and exit 0 (0 API calls)")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    cfg = _runtime_settings()
    if args.print_production_profile:
        try:
            pricing_cfg = load_pricing_config(cfg.config_dir)
        except ConfigValidationError as exc:
            print(f"Yapilandirma dogrulama hatasi: {exc}", file=sys.stderr)
            return 2
        profile = build_mistral_production_profile(cfg, pricing_cfg.default_max_total_cost_usd)
        print(json.dumps(profile, ensure_ascii=False, indent=2))
        return 0
    prompt_path = cfg.prompt_file
    if args.self_test and not prompt_path.exists():
        fallback_prompt = AUTOMATION_DIR / "tests" / "fixtures" / "sanitized_prompt.md"
        if fallback_prompt.exists():
            prompt_path = fallback_prompt
    if not prompt_path.exists():
        print(f"Prompt dosyasi bulunamadi: {prompt_path}", file=sys.stderr)
        return 2
    template = prompt_path.read_text(encoding="utf-8")

    if args.self_test:
        return run_self_test(template)

    mode_tag = "replay" if args.replay_json else ("dryrun" if args.dry_run else "run")
    setup_logging(mode_tag=mode_tag)

    try:
        active_searches, guardrails_cfg, pricing_cfg = validate_all_configs(cfg.config_dir)
    except ConfigValidationError as exc:
        logging.error("Yapilandirma dogrulama hatasi: %s", exc)
        return 2

    pricing_map = dict(pricing_cfg.model_pricing_per_m)
    model = args.model.strip() or MODEL_DEFAULT
    model_slug = slugify_model(model)
    max_total_cost = float(args.max_total_cost)
    if args.max_est_cost is not None:
        max_total_cost = min(max_total_cost, float(args.max_est_cost))

    explicit_sample_mode: bool | None = None
    coverage_gaps: list[dict[str, Any]] = []
    if args.live_gdelt:
        if args.dry_run or args.replay_json:
            logging.error("--dry-run ve --replay-json yerel --input-json ile calisir; --live-gdelt ile kullanilamaz.")
            return 2
        start_utc, end_utc, start_date, end_date = date_window()
        run_date = end_date
        searches_to_run = SEARCHES if len(SEARCHES) != len(active_searches) or tuple(SEARCHES) != active_searches else list(active_searches)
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
        if not collection.candidates:
            if collection.all_queries_failed:
                logging.error("Tum GDELT sorgulari basarisiz oldu (%d kapsam boslugu).", len(collection.coverage_gaps))
            else:
                logging.error("Islenecek aday bulunamadi.")
            return 3
        coverage_gaps = list(collection.coverage_gaps)
        inspected = enrich_candidates(
            collection.candidates,
            settings=cfg,
            max_pages=MAX_PAGES_TO_INSPECT,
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
        checkpoint_file = output_path("gdelt_candidates", run_date, "json")
        try:
            write_json_atomic(checkpoint_file, checkpoint_payload)
        except Exception as exc:
            logging.error("Ham aday checkpoint dosyasi yazilamadi; Mistral cagrilmadi: %s", redact(str(exc)))
            return 4
        logging.info("Ham aday checkpoint kaydedildi: %s", checkpoint_file)
        input_label = str(checkpoint_file)
        total_pool_count = len(inspected)
        explicit_sample_mode = False
    elif args.input_json:
        if not args.input_json.exists():
            logging.error("Girdi JSON dosyasi bulunamadi: %s", args.input_json)
            return 2
        ctx = extract_checkpoint_context(args.input_json, TZ)
        run_date = ctx["run_date"]
        start_date = ctx["start_date"]
        end_date = ctx["end_date"]
        inspected = ctx["candidates"]
        total_pool_count = ctx["total_pool_count"]
        explicit_sample_mode = ctx["explicit_sample_mode"]
        coverage_gaps = list(ctx["coverage_gaps"])
        input_label = str(args.input_json)
    else:
        logging.error("--input-json veya --live-gdelt seceneklerinden biri belirtilmelidir.")
        return 2

    if not inspected:
        logging.error("Islenecek aday bulunamadi.")
        return 3

    inspected = assign_candidate_ids(inspected)
    if args.sample_size > 0 and args.sample_size < len(inspected):
        is_sample = True
    elif explicit_sample_mode is not None:
        is_sample = bool(explicit_sample_mode)
    elif args.input_json is not None:
        is_sample = "sample" in args.input_json.name.lower()
    else:
        is_sample = False
    selected = select_stratified_sample(inspected, args.sample_size) if (args.sample_size > 0 and args.sample_size < len(inspected)) else inspected
    scope_tag = "sample" if is_sample else "full"

    if args.dry_run:
        read_only_ledger = WeeklyBudgetLedger(resolve_budget_state_dir(cfg), TZ)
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
            provider_name="mistral",
            pricing_map=pricing_map,
            allow_unknown_pricing=args.allow_unknown_pricing,
            budget_ledger=read_only_ledger,
        )
        dryrun_out = output_path(f"{model_slug}_{scope_tag}_dryrun", run_date, "json")
        write_json_atomic(dryrun_out, plan)
        logging.info(
            "DRY_RUN_READY: candidates=%d batches=%d worst_case_cost=%s ceiling=$%.4f within_ceiling=%s file=%s",
            plan["total_candidates"],
            plan["planned_batches"],
            f"${plan['total_worst_case_cost_usd']:.6f}" if plan["total_worst_case_cost_usd"] is not None else "unknown",
            plan["max_total_cost_usd"],
            plan["all_batches_fit_within_ceiling"],
            dryrun_out,
        )
        return 0 if plan["all_batches_fit_within_ceiling"] else 5

    if args.replay_json:
        if not args.replay_json.exists():
            logging.error("Replay JSON dosyasi bulunamadi: %s", args.replay_json)
            return 2
        prefix_base = f"{model_slug}_{scope_tag}_local_validation"
        consolidated, _audit, out_json, out_audit, out_md, exit_code = run_offline_replay_pipeline(
            replay_json_path=args.replay_json,
            inbox_dir=MISTRAL_INBOX_DIR,
            prefix_base=prefix_base,
            tz=TZ,
            template=template,
            selected=selected,
            start_date=start_date,
            end_date=end_date,
            run_date=run_date,
            model=model,
            batch_size=args.batch_size,
            max_tokens=args.max_tokens,
            max_total_cost=max_total_cost,
            mode_label="Local Replay Validation (0 API call)",
            input_label=input_label,
            total_pool_count=total_pool_count,
            is_sample=is_sample,
            provider_name="mistral",
            pricing_map=pricing_map,
            coverage_gaps=coverage_gaps,
            guardrails=guardrails_cfg,
            schema_version="mistral_osint_v3_candidate_id",
        )
        logging.info(
            "REPLAY_VALIDATION_DONE: accounting=%s validated=%d rejected=%d downgrades=%d files=(%s, %s, %s)",
            consolidated["accounting"]["accounting_check_passed"],
            consolidated["accounting"]["validated_count"],
            consolidated["accounting"]["rejected_or_incomplete_count"],
            consolidated["summary_counts"]["relevance_overclaims_downgraded"],
            out_json,
            out_audit,
            out_md,
        )
        return exit_code

    api_key = load_env_secret("MISTRAL_API_KEY", env_file=ENV_FILE, load_dotenv_fn=load_dotenv)
    if api_key:
        _register_log_secret(api_key)
    if not api_key:
        logging.error("MISTRAL_API_KEY bulunamadi. automation/.env dosyasini kontrol edin.")
        return 2

    prefix_base = f"{model_slug}_{scope_tag}"
    budget_state_dir = resolve_budget_state_dir(cfg)
    weekly_budget_cap = min(float(pricing_cfg.default_max_total_cost_usd), float(max_total_cost))
    exec_source = "scheduled_or_live_gdelt" if args.live_gdelt else "cli_input_json"
    budget_ledger = WeeklyBudgetLedger(budget_state_dir, TZ)
    exec_lock = PaidExecutionLock(
        budget_state_dir,
        provider="mistral",
        model=model,
        tz=TZ,
        execution_source=exec_source,
    )
    try:
        exec_lock.acquire()
    except ExecutionLockError as exc:
        logging.error("Es zamanli ucretli calistirma kilidi engellendi (Mistral cagrilmadi): %s", exc)
        return 5

    try:
        if args.structured:
            batch_dir = allocate_batch_dir(prefix_base, run_date)

            def live_completion(messages: list[dict[str, str]], _b_idx: int, _b_cands: list[dict[str, Any]]) -> tuple[int, dict[str, Any], str]:
                return run_mistral_completion(api_key, model, messages, max_tokens=args.max_tokens, structured=True)

            consolidated, audit, exit_code = _pipeline_execute_structured(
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
                completion_fn=live_completion,
                mode_label="Structured Safeguarded Batched Run",
                input_label=input_label,
                total_pool_count=total_pool_count,
                is_sample=is_sample,
                stop_on_critical_provenance=args.stop_on_critical_provenance,
                provider_name="mistral",
                pricing_map=pricing_map,
                allow_unknown_pricing=args.allow_unknown_pricing,
                coverage_gaps=coverage_gaps,
                guardrails=guardrails_cfg,
                schema_version="mistral_osint_v3_candidate_id",
                budget_ledger=budget_ledger,
                weekly_budget_cap_usd=weekly_budget_cap,
                run_id=exec_lock.run_id,
            )
            if exit_code == 4 and consolidated["meta"]["halt_reason"].startswith("batch_1_connection_error_http_0"):
                shutil.rmtree(batch_dir, ignore_errors=True)
                logging.error("Ilk partide ag/baglanti hatasi (HTTP 0); bos cikti olusturulmadan durduruldu.")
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
                "RUN_COMPLETE: accounting=%s validated=%d rejected=%d unprocessed=%d cost=%s files=(%s, %s, %s)",
                consolidated["accounting"]["accounting_check_passed"],
                consolidated["accounting"]["validated_count"],
                consolidated["accounting"]["rejected_or_incomplete_count"],
                consolidated["accounting"]["unprocessed_count"],
                consolidated["meta"]["estimated_cost_usd"],
                out_json,
                out_audit,
                out_md,
            )
            return exit_code

        prompt = build_model_prompt(template, selected, start_date, end_date, run_date, is_sample=is_sample)
        messages = [{"role": "user", "content": prompt}]
        _, worst_est = estimate_worst_case_cost_usd(model, messages, args.max_tokens)
        if worst_est is None and not args.allow_unknown_pricing:
            logging.error("Model fiyatlandirmasi bilinmiyor (%s). Katı butce politikasi geregi istek gonderilmedi.", model)
            return 5
        if worst_est is not None and worst_est > max_total_cost:
            logging.error("Tahmini ust maliyet ($%s) siniri ($%s) asiyor. Istek gonderilmedi.", worst_est, max_total_cost)
            return 5

        ledger_entry_id, ledger_halt = budget_ledger.check_and_reserve_batch(
            provider="mistral",
            model=model,
            max_tokens=args.max_tokens,
            structured=False,
            candidates=selected,
            batch_index=1,
            batch_worst_cost=worst_est,
            weekly_cap_usd=weekly_budget_cap,
            allow_unknown_pricing=args.allow_unknown_pricing,
            run_id=exec_lock.run_id,
        )
        if ledger_halt:
            logging.error("Haftalik butce/tekrar gonderim korumasi devrede (%s). Istek gonderilmedi.", ledger_halt)
            return 5

        provider = MistralProvider(
            api_key=api_key,
            settings=cfg,
            endpoint=MISTRAL_ENDPOINT,
            pricing_map=pricing_map,
            allow_env_lookup=False,
        )
        try:
            resp = provider.complete(
                ProviderRequest(
                    model=model,
                    messages=messages,
                    max_tokens=args.max_tokens,
                    structured=False,
                )
            )
        except Exception as exc:
            if ledger_entry_id is not None:
                budget_ledger.finalize_batch_entry(
                    ledger_entry_id,
                    resp=None,
                    unexpected_error=f"{type(exc).__name__}:{exc}",
                )
            raise
        if ledger_entry_id is not None:
            budget_ledger.finalize_batch_entry(ledger_entry_id, resp=resp)
        if not resp.ok:
            logging.error("Mistral API cagrisi basarisiz (otomatik yeniden deneme YOK): HTTP %s | %s", resp.http_status or 0, resp.error)
            return 4
        _, unmatched = audit_urls(resp.raw_text, selected)
        report_out = output_path(f"{prefix_base}_raw", run_date, "md")
        md_text = render_mistral_legacy_markdown(
            resp.raw_text,
            run_date=run_date,
            requested_model=model,
            actual_model=resp.actual_model or model,
            finish_reason=resp.finish_reason,
            prompt_tokens=resp.prompt_tokens,
            completion_tokens=resp.completion_tokens,
            total_tokens=resp.total_tokens,
            estimated_cost_usd=resp.estimated_cost_usd,
            unmatched_urls=unmatched,
            is_sample=is_sample,
        )
        write_text_atomic(report_out, md_text)
        logging.info("HTTP_STATUS: %s | TOKENS: total=%s | REPORT: %s", resp.http_status, resp.total_tokens, report_out)
        return 0
    finally:
        exec_lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
