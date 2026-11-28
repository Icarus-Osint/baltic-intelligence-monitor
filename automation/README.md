# Baltic OSINT Research Agent — Analyst & Architecture Guide

Automated multi-stage Open-Source Intelligence (OSINT) discovery, provenance-locked triage, and CSV quality-assurance pipeline supporting independent GDELT collection, pluggable LLM analysis (**Mistral as the sole proposed active production provider** using `mistral-small-latest`, with the standalone Gemini adapter/tests preserved for archival regression parity only), deterministic safeguard validation, and strict 15-column final CSV verification.

> **Research Integrity Principle:** Automated pipelines perform **Stage 1 source discovery, page-access pre-checks, and triage only**. Neither HTTP 200 responses nor LLM classifications ever prove factual accuracy or grant `"Verified"` status. Records with unresolved hard geographic/provenance errors are quarantined into `rejected_or_incomplete_records` and blocked from final CSV export. Independent primary verification remains mandatory before curated CSV publication.

---

## 1. System Architecture

```mermaid
flowchart LR
    CFG["config/*.json\n(queries, guardrails, pricing)"] --> COL["pipeline/collect.py\n& gdelt_collector.py"]
    GDELT["GDELT DOC 2.0 API"] --> COL
    WEB["Public Web Pages\n(Non-bypassing HTTP check)"] --> COL
    COL --> CHK["Atomic Raw Checkpoint\ngdelt_candidates_YYYY-MM-DD.json\n(Stable candidate_ids + coverage_gaps)"]

    CHK --> PA["pipeline/analyze.py\n(Provider-agnostic batches & cost caps)"]
    PA --> GP["providers/gemini.py\n(Optional SDK, zero retries)"]
    PA --> MP["providers/mistral.py\n(Direct HTTP, zero retries)"]

    GP --> VAL["validation/\n(provenance, guardrails, accounting)"]
    MP --> VAL

    VAL --> EXP["export/\n(json_exporter, markdown_exporter)"]
    EXP --> OUT["Structured JSON + Audit JSON + Markdown\n+ Per-batch raw JSON"]

    EXP --> QA["export/csv_qa.py\n& validate_osint_csv.py"]
    CHK --> QA
    REV["Human / Antigravity\nPrimary Reconciliation"] --> QA
    QA --> CSV["Validated 15-Column Final CSV\n(Formula-safe, UTF-8 Excel BOM)"]
```

### Core Guarantees
- **Provider Independence:** Collection (`collect_osint_sources.py`), CSV QA (`validate_osint_csv.py`), and `MistralProvider` work completely without the optional Gemini SDK or `GEMINI_API_KEY`.
- **Two-Stage Verification Separation:** Stage 1 sets `"Partially verified"` (only with HTTP 200 + extracted text) or `"Not verified"`. It strictly prohibits `"Verified"` and always marks factual claims `"Pending Antigravity primary inspection"`.
- **Zero-Discard Accounting:** Every input candidate is deterministically accounted for across `validated_records`, `rejected_or_incomplete_records`, and `unprocessed_records`, with `duplicate_candidates` and `overflow_candidates` preserved in checkpoints.
- **Cost & Retry Safety:** Zero automatic SDK/HTTP retries (`max_retries=0`, Gemini `attempts=1`), zero automatic fallback between providers or paid models, and strict budget blocking when model pricing is unverified or worst-case cost exceeds `--max-total-cost`.

---

## 2. Directory Structure & Module Responsibilities

```text
<PROJECT_ROOT>/automation/
├── collect_osint_sources.py         # Standalone GDELT + page enrichment CLI (zero LLM imports)
├── run_gemini_research.py           # Gemini CLI (default legacy Markdown + explicit --structured)
├── run_mistral_research.py          # Mistral CLI (--structured, --dry-run, --replay-json, --self-test)
├── test_mistral_connection.py       # Single-request Mistral smoke test
├── validate_osint_csv.py            # Offline 15-column CSV QA & cross-format integrity CLI
├── requirements-core.txt            # Core packages (collection, Mistral, CSV QA — no Gemini SDK)
├── requirements-gemini.txt          # Core packages + optional google-genai SDK
├── requirements.txt                 # Default setup profile (-r requirements-gemini.txt)
├── setup.bat / run_now.bat          # Windows venv setup and double-click runner
├── install_weekly_task.ps1          # Windows Task Scheduler registration helper
├── remove_weekly_task.ps1           # Windows Task Scheduler removal helper
├── .env.example                     # Safe credential template (copy to automation/.env)
├── config/
│   ├── queries.json                 # GDELT category definitions & Boolean queries
│   ├── guardrails.json              # Allowed enums, official domain regexes & thesis guardrails
│   └── pricing.json                 # Verified USD pricing per 1M tokens + default cost cap
├── osint_agent/
│   ├── config.py / config_loader.py # Settings resolution & strict external config validation
│   ├── logging_utils.py             # Centralized SecretRedactingFilter for logs & tracebacks
│   ├── url_utils.py                 # Lossless URL comparison normalization (strips tracking only)
│   ├── http_client.py               # Explicit-policy HTTP client + endpoint Retry-After deferral
│   ├── models.py                    # Unified CandidateRecord contract & stable ID assignment
│   ├── deduplicator.py              # URL-normalized deduplication retaining metadata
│   ├── gdelt_collector.py           # GDELT DOC 2.0 queries, coverage gaps & HTML metadata check
│   ├── providers/
│   │   ├── base.py                  # BaseLLMProvider Protocol, ProviderRequest/Response, cost math
│   │   ├── gemini.py                # Independent Gemini SDK adapter (lazy import, zero retries)
│   │   └── mistral.py               # Independent Mistral HTTP adapter (zero retries)
│   ├── validation/
│   │   ├── guardrails.py            # 4-tier relevance guard, official domain & narrative consistency
│   │   ├── provenance.py            # candidate_id locking, URL audit & batch validation
│   │   └── accounting.py            # Zero-discard accounting invariant & dataset consolidation
│   ├── export/
│   │   ├── json_exporter.py         # Atomic JSON & raw per-batch export
│   │   ├── markdown_exporter.py     # Atomic legacy & safeguarded consolidated Markdown export
│   │   └── csv_qa.py                # 15-column CSV validator, safe exporter & cross-format QA
│   └── pipeline/
│       ├── collect.py               # LLM-free GDELT collection, enrichment & checkpointing
│       ├── analyze.py               # Provider-agnostic batch execution, dry-run & replay runner
│       └── self_test.py             # Offline adversarial safeguard verification suite
└── tests/                           # Offline unittest suite (socket network access blocked)
```

---

## 3. Installation & Dependency Profiles

Tested baseline environment:
- **Python:** `3.15.2` (64-bit Windows compatible)
- **Core dependencies (`requirements-core.txt`):**
  - `python-dotenv==1.2.4` (`>=1.0.1`)
  - `requests==2.34.2` (`>=2.31.0`, with `urllib3==2.8.0`)
  - `beautifulsoup4==4.15.0` (`>=4.12.0`)
  - `tzdata==2026.6` (`>=2024.1`)
- **Optional Gemini dependency (`requirements-gemini.txt`):**
  - `google-genai==3.6.1` (`>=1.0.0`)

### Clean Installation (Windows PowerShell)
```powershell
cd automation
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip

# Option A (Proposed Mistral-Only Production Profile — NO Gemini SDK / Google billing needed):
.\.venv\Scripts\python.exe -m pip install -r requirements-core.txt

# Option B (Full Archive / Dev Parity Install, includes optional google-genai SDK):
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```
> **Mistral-Only Production Profile:** Production weekly automation uses `requirements-core.txt` and `MISTRAL_API_KEY` (`mistral-small-latest`). Neither `google-genai` nor `GEMINI_API_KEY` is required. The Gemini adapter and tests remain preserved for archival regression parity only (zero automatic fallback).

---

## 4. Safe API Credential Management

1. Copy `automation/.env.example` to `automation/.env`.
2. Fill in `MISTRAL_API_KEY` for active Mistral-only production runs (keep `GEMINI_API_KEY` optional/unused).
3. **Never** commit `automation/.env` or paste API tokens inside `config/*.json` (`config_loader.py` blocks credential keys/tokens in JSON configs at startup).
4. Missing credentials for an **unused** provider never stop unrelated commands (`collect_osint_sources.py`, `validate_osint_csv.py`, and `run_mistral_research.py` never require `GEMINI_API_KEY`).

---

## 5. Analyst CLI Command Reference

Always run commands from `<PROJECT_ROOT>` using the virtual environment interpreter (`-B` avoids `__pycache__` clutter):

### Collection-Only Commands (Zero LLM Costs, No LLM Keys Needed)
```powershell
# Collect live GDELT candidates + inspect web metadata into atomic checkpoint JSON
automation\.venv\Scripts\python.exe -B automation\collect_osint_sources.py

# Collect GDELT discovery URLs only (skip HTML page fetching)
automation\.venv\Scripts\python.exe -B automation\collect_osint_sources.py --skip-page-inspection

# Enrich an existing checkpoint without re-querying GDELT (e.g., inspect top 60 pages)
automation\.venv\Scripts\python.exe -B automation\collect_osint_sources.py --enrich-json path\to\checkpoint.json --max-pages 60
```

### Offline Verification, Dry-Run & Replay Commands (Zero Live API Cost)
```powershell
# Print canonical Mistral-only operational production profile (0 API calls)
automation\.venv\Scripts\python.exe -B automation\run_mistral_research.py --print-production-profile

# Adversarial offline self-test of all validation, accounting, cost & retry safeguards
automation\.venv\Scripts\python.exe -B automation\run_mistral_research.py --self-test

# Full offline unittest suite (network blocked via OfflineTestCase)
automation\.venv\Scripts\python.exe -B -m unittest discover -s automation/tests -t automation -v

# Mistral cost & batch estimate on existing checkpoint (exit 0 if within ceiling, exit 5 if over/unpriced)
automation\.venv\Scripts\python.exe -B automation\run_mistral_research.py --input-json path\to\gdelt_candidates_YYYY-MM-DD.json --structured --dry-run --max-total-cost 0.10

# Gemini dry-run plan (exit 5 unless --allow-unknown-pricing is explicitly supplied or rates exist in pricing.json)
automation\.venv\Scripts\python.exe -B automation\run_gemini_research.py --input-json path\to\gdelt_candidates_YYYY-MM-DD.json --structured --dry-run --allow-unknown-pricing

# Replay saved JSON model output through shared validation engine (0 API calls)
automation\.venv\Scripts\python.exe -B automation\run_mistral_research.py --input-json path\to\gdelt_candidates_YYYY-MM-DD.json --replay-json path\to\saved_response.json
automation\.venv\Scripts\python.exe -B automation\run_gemini_research.py --input-json path\to\gdelt_candidates_YYYY-MM-DD.json --replay-json path\to\saved_response.json
```

### Live LLM Commands
```powershell
# Mistral: Safeguarded structured batched triage from existing checkpoint (within $0.10 ceiling)
automation\.venv\Scripts\python.exe -B automation\run_mistral_research.py --input-json path\to\gdelt_candidates_YYYY-MM-DD.json --structured --max-total-cost 0.10

# Mistral: Single-request connection smoke test (ministral-3b-latest, 16 max tokens, 0 retries)
automation\.venv\Scripts\python.exe -B automation\test_mistral_connection.py

# Gemini: Preserved weekly scheduled-task legacy Markdown mode
automation\.venv\Scripts\python.exe -B automation\run_gemini_research.py

# Gemini: Re-analyze existing checkpoint in legacy Markdown mode (skips GDELT)
automation\.venv\Scripts\python.exe -B automation\run_gemini_research.py --input-json path\to\gdelt_candidates_YYYY-MM-DD.json

# Gemini: Explicit structured JSON mode via shared validation & accounting engine
automation\.venv\Scripts\python.exe -B automation\run_gemini_research.py --input-json path\to\gdelt_candidates_YYYY-MM-DD.json --structured --allow-unknown-pricing
```

### CSV Quality Assurance & Cross-Format Integrity Commands
```powershell
# Validate a 15-column curated CSV + check inventory URL membership & coverage gaps
automation\.venv\Scripts\python.exe -B automation\validate_osint_csv.py `
  --csv path\to\weekly_sources_YYYY-MM-DD.csv `
  --inventory-json path\to\gdelt_candidates_YYYY-MM-DD.json

# Verify consistency across CSV, raw checkpoint, structured JSON, audit JSON, and Markdown
automation\.venv\Scripts\python.exe -B automation\validate_osint_csv.py `
  --csv path\to\weekly_sources_YYYY-MM-DD.csv `
  --inventory-json path\to\gdelt_candidates_YYYY-MM-DD.json `
  --structured-json path\to\model_structured_YYYY-MM-DD.json `
  --audit-json path\to\model_audit_YYYY-MM-DD.json `
  --markdown path\to\model_raw_YYYY-MM-DD.md `
  --report-json path\to\qa_report.json
```

---

## 6. Cost Controls, Weekly Budget Ledger & Execution Clarity

- **Execution Modes:** Outputs clearly record `execution_mode` (`collection_only`, `offline_dry_run`, `offline_replay`, `offline_self_test`, `live_structured_llm`).
- **Strict Pricing Rule:** `config/pricing.json` only stores verified list rates. If a model's pricing is absent, `estimated_cost_usd` is recorded as `None` (`unknown`) — **never `$0.0`**.
- **Strict Budget Gate:** Structured runs without verified pricing exit with code `5` before batch 1 unless `--allow-unknown-pricing` is explicitly passed.
- **Persistent Weekly Budget Ledger & Execution Lock (`budget_ledger.py`):** Live Mistral runs store write-ahead conservative batch reservations, finalized usage calculations, duplicate-batch SHA-256 fingerprints, and an exclusive `paid_execution.lock` outside Git and private research outputs (`OSINT_BUDGET_STATE_DIR` or `%LOCALAPPDATA%\OSINT-Research\runtime_budget`). This prevents concurrent manual/scheduled paid runs, blocks automatic duplicate batch resubmissions, counts interrupted/uncertain requests conservatively against the weekly `$0.10` ceiling, and fails safely (exit `5`) if ledger state is corrupt or inconsistent.
- **Calculated Usage vs Official Billing Disclaimer:** Token-based costs (`pricing.json`) and dry-run ceiling checks are local heuristic calculations from published list rates; they **do NOT guarantee official provider billing invoices**. Maintain a provider-side spend limit in Mistral Console as an external backstop.
- **Helper Script Safety (`run_now.bat` & `install_weekly_task.ps1`):** `run_now.bat` defaults to offline `--dry-run` (`--self-test` fallback) and requires typing exact `EVET-MISTRAL` for live paid runs. `install_weekly_task.ps1` defaults to preview-only mode, registers `OSINT Mistral Weekly Research` initially `Disabled`, refuses enabling while `OSINT Gemini Weekly Research` is active or `StartBoundary` is in the past, and never triggers an immediate paid run.
- **Critical Warning (`--allow-unknown-pricing`):** Passing `--allow-unknown-pricing` **does NOT guarantee free-tier usage**. Standard provider billing rates, rate limits, and quota tiers still apply to your API key.
- **Legacy Gemini Scheduled Mode Limitations:** The legacy `run_gemini_research.py` Markdown mode uses a single unstructured prompt without `pricing.json` token-cost ceilings or JSON provenance locking; it remains preserved solely for archival compatibility (`OSINT Gemini Weekly Research` is `Disabled`).
- **Exit Codes:** `0` = success/QA pass | `1` = CSV/QA failure | `2` = missing config/file/API key | `3` = zero GDELT candidates | `4` = checkpoint write or single-attempt API error | `5` = cost/weekly budget ceiling, execution lock, or duplicate-batch block | `6` = critical provenance failure halt (`--stop-on-critical-provenance`).

---

## 7. Maintaining Queries & Rules Without Editing Python

Non-developer analysts update external JSON configs under `automation/config/` (validated strictly before any network call):
1. **`automation/config/queries.json`:** Add, edit, or reorder objects in `gdelt_searches` (`{"category": "...", "query": "..."}`). Duplicate categories or empty queries fail fast with exit code `2`.
2. **`automation/config/guardrails.json`:** Maintain `known_non_official_domains`, regexes (`official_institution_domain_re`, `estonia_latvia_evidence_re`, `derussification_policy_evidence_re`, `comparative_context_evidence_re`), and required structured fields. `"Verified"` is permanently forbidden in `allowed_page_access_statuses`.
3. **`automation/config/pricing.json`:** Update `default_max_total_cost_usd` or add `[input_usd_per_1m, output_usd_per_1m]` for verified models. Never place API keys or tokens inside any JSON file.

---

## 8. Troubleshooting, Backup & Rollback

- **Missing optional Gemini SDK:** `Mistral`, `collect_osint_sources.py`, and `validate_osint_csv.py` run cleanly using `requirements-core.txt`. To enable Gemini, run `pip install -r automation/requirements-gemini.txt`.
- **GDELT HTTP 429 / Long `Retry-After`:** The collector does not shorten waits exceeding `max_retry_after_sec`; remaining categories sharing that rate-limited endpoint defer immediately (`attempts=0`) and are transparently documented in `coverage_gaps`. Wait out the server cooldown before retrying.
- **Rerun File Collisions:** Output allocators automatically append `_rerun_HH-MM-SS` so historical research files are never overwritten; all JSON, Markdown, and CSV writes are atomic (`temp file -> fsync -> os.replace`).
- **Rollback Procedure (Non-Destructive):** Keep a timestamped zip + SHA-256 checksum backup outside version control before deploying config/code changes. To roll back safely, **never** use `git reset --hard` or `git clean` in the research workspace and **keep `OSINT Gemini Weekly Research` Disabled** (billing unresolved). Instead, disable `OSINT Mistral Weekly Research`, verify zero active Python automation processes, run an audited `git revert -m 1 <merge_commit_sha>` on `main` (or restore only verified tracked code files from the backup ZIP), and preserve all research data, `.env`, `logs/`, and runtime budget ledger records.

---

## 9. Extending the System

### Adding a New Data Source Collector
1. Create `automation/osint_agent/<source>_collector.py` using `HttpClient` with an explicit `HttpPolicy` (respecting `Retry-After` and non-bypass of HTTP 403/WAF blocks).
2. Normalize all collected items into `CandidateRecord.from_dict(...).to_dict()`, assign stable `candidate_id` values via `assign_candidate_ids`, and record failures in explicit `coverage_gaps` diagnostics.
3. Merge candidates in `pipeline/collect.py` via `deduplicate_candidates(...)` and add unit tests using `OfflineTestCase` in `automation/tests/`.

### Adding a New LLM Provider Adapter
1. Create `automation/osint_agent/providers/<name>.py` implementing `BaseLLMProvider` (`estimate_worst_case_cost`, `estimate_actual_cost`, `complete` returning `ProviderResponse`).
2. Keep any provider-specific SDK import lazy (inside `complete()`), disable SDK/HTTP automatic retries (`0`), redact secrets via `redact_text`, keep missing token usage as `None`, and return `pricing_known=False` unless verified rates exist in `config/pricing.json`.
3. Pass an instance of your adapter into `execute_batched_structured_pipeline(..., provider=adapter)`; zero edits to validation, export, or other providers are needed.
