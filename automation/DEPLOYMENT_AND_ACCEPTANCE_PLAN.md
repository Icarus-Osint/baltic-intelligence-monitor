# Deployment & Controlled Live Acceptance Plan (Planning Document Only)

> **Status:** Planning document produced at the end of Phase 4 inside the isolated development worktree (`refactor/modular-osint-architecture`). **Zero live tests, zero Git merges into `main`, and zero scheduled-task modifications have been executed.** Proceed only after explicit user review and approval.

---

## 1. Pre-Deployment Baseline Protection & Backup

Before merging `refactor/modular-osint-architecture` into the operational repository on `main`:

1. **Create a Fresh Timestamped Backup Outside Project & OneDrive:**
   - Destination pattern: `<LOCAL_BACKUP_ROOT>/automation_pre_deploy_<YYYY-MM-DD_HH-MM-SS>.zip`
   - Include ONLY operational code, configs, `.env.example`, batch/PowerShell wrappers, and offline tests. **Exclude** `.env`, `logs/`, `.venv/`, and thesis data folders (`01_Sources/`, `02_Raw_Data/`, `03_Academic_Literature/`, `05_Analysis/`).
2. **Generate & Verify SHA-256 Manifest:**
   - Record `sha256` hashes for every backed-up file and test archive readability before touching the operational working tree.
3. **Snapshot Operational Git State & Windows Scheduled Task:**
   - Confirm `main` HEAD commit and verify clean working tree status.
   - Export XML definition of scheduled task `OSINT Gemini Weekly Research` (`Export-ScheduledTask`) as an instant task-restore backup.

---

## 2. Git Integration Strategy

1. Verify all offline unit & integration tests pass cleanly on the worktree HEAD (`python -B -m unittest discover -s automation/tests -t automation -v`).
2. Inspect `git diff --stat main..refactor/modular-osint-architecture` and audit `.gitignore` to ensure the default-deny allowlist remains intact (`.env`, logs, `.venv/`, raw data, thesis directories stay ignored).
3. In the operational workspace on `main`, fast-forward or `--no-ff` merge `refactor/modular-osint-architecture` locally **only** after approval:
   - Never run `git add .` indiscriminately.
   - Do not push to any remote or create a GitHub repository unless explicitly instructed.
4. Immediately verify `automation/.env` (untracked) remains intact and untouched after merge.

---

## 3. Required Configuration & Environment Verification

Confirm the following exist and validate cleanly before running any smoke test:
- `automation/.env` present locally (untracked) with required keys (`GEMINI_API_KEY` and/or `MISTRAL_API_KEY`).
- `automation/config/queries.json` (valid non-empty categories, zero duplicates).
- `automation/config/guardrails.json` (`"Verified"` forbidden in Stage 1 enums; regexes compile cleanly).
- `automation/config/pricing.json` (`default_max_total_cost_usd` positive, verified Mistral rates present).
- Prompt file (`00_Rules/free_tier_source_discovery_prompt.md`) readable and unchanged.

---

## 4. Pre-Deployment & Post-Deployment Checks

### Pre-Deployment Checklist (In Worktree)
- [ ] All offline tests (`unittest` on fixtures & read-only baseline data) pass with `0` failures, `0` errors, `0` skipped.
- [ ] `run_mistral_research.py --self-test` exits `0` (`SELF_TEST_PASSED`).
- [ ] `validate_osint_csv.py` validates baseline CSV cleanly against baseline checkpoint (`rc=0`).
- [ ] Security audit confirms zero embedded secrets, `.env` files, or private paths in tracked files.
- [ ] No `__pycache__` artifacts staged in Git.

### Post-Deployment Checklist (On Operational Workspace After Approved Merge)
- [ ] `git status --short` shows clean working tree on `main`; untracked `automation/.env`, `00_Rules/`, `01_Sources/`, `02_Raw_Data/`, `03_Academic_Literature/`, `05_Analysis/` are intact.
- [ ] Run offline checks again inside the operational workspace:
  - `python -B automation/run_mistral_research.py --self-test`
  - `python -B automation/run_mistral_research.py --input-json 02_Raw_Data/Gemini_Inbox/gdelt_candidates_2026-11-22.json --structured --dry-run`
  - `python -B automation/validate_osint_csv.py --csv 01_Sources/weekly_sources_2026-11-22.csv --inventory-json 02_Raw_Data/Gemini_Inbox/gdelt_candidates_2026-11-22.json`
- [ ] Verify Windows Scheduled Task `OSINT Gemini Weekly Research` still points to `automation\.venv\Scripts\python.exe` and `automation\run_gemini_research.py` and remains in `Ready` state.

---

## 5. Controlled Live Acceptance Testing Plan (Execute Only With Explicit Approval)

Run stages sequentially with explicit stop-gates and **pre-approved micro-budgets**:

### Stage A — Small Controlled Live GDELT Collection Test (`$0.00` LLM Cost)
1. **Command:** Run `collect_osint_sources.py --max-pages 5` into a temporary/sandbox inbox output directory.
2. **Pass Criteria:**
   - Exit code `0` (or documented `coverage_gaps` without crash on GDELT 429).
   - Valid `schema_version: "2.0"` JSON written atomically with stable `C001..CNN` `candidate_id`s, `overflow_candidates` (if applicable), and non-shortened `Retry-After` handling.
   - `google.genai` and `mistral` remain unused/unbilled.

### Stage B — Separate Mistral Smoke & Micro-Sample Test (Explicit Budget Approval Required)
1. **Pre-approval Required:** User approves up to **`$0.02`** USD for smoke + 4-candidate micro-batch test.
2. **Dry-Run Gate:** Run `run_mistral_research.py --input-json <checkpoint> --sample-size 4 --structured --dry-run --max-total-cost 0.02`; confirm `all_batches_fit_within_ceiling == True` before spending anything.
3. **Connectivity Smoke Test:** Run `test_mistral_connection.py` (1 request, `ministral-3b-latest`, `max_tokens=16`, 0 retries); verify `HTTP_STATUS: 200` and token counts.
4. **Structured Sample Test:** Run `run_mistral_research.py --input-json <checkpoint> --sample-size 4 --structured --max-total-cost 0.02`; verify `accounting_check_passed == True`, `exit_code == 0`, actual spent cost `<= $0.02`, no `Verified` records emitted, and cross-format consistency via `validate_osint_csv.py` arguments (`--structured-json`, `--audit-json`, `--markdown`).

### Stage C — Separate Gemini Smoke Test (Explicit Quota / Tier Approval Required)
1. **Pre-approval Required:** User confirms active Gemini API tier/quota expectations and approves either legacy mode or explicit `--structured --allow-unknown-pricing` (understanding `--allow-unknown-pricing` does NOT guarantee free tier).
2. **Dry-Run Gate:** Run `run_gemini_research.py --input-json <checkpoint> --sample-size 4 --structured --dry-run --allow-unknown-pricing` (`$0.00`).
3. **Structured Micro-Sample Test (if approved):** Run `run_gemini_research.py --input-json <checkpoint> --sample-size 4 --structured --allow-unknown-pricing`; verify `GenerateContentConfig` JSON output, `usage_metadata` extraction (`None` reported honestly if absent, cost marked `unknown` until verified rates exist in `pricing.json`), `accounting_check_passed == True`, and zero repair retries.
4. **Legacy Scheduled Mode Check (if approved):** Run `run_gemini_research.py --input-json <checkpoint>` into a temporary sandbox or verify weekly log format produces `Gemini Free-Tier OSINT Source Discovery`.

---

## 6. Scheduled Task Decision Matrix (`OSINT Gemini Weekly Research`)

> **Decision Governance:** Do **NOT** change the Windows Scheduled Task automatically. Choose Option A or Option B explicitly before or after deployment.

| Dimension | Option A: Retain Legacy Markdown Mode (`run_gemini_research.py`) | Option B: Migrate Scheduled Task to Structured Mode (`run_gemini_research.py --structured ...`) |
|---|---|---|
| **Behavioral Stability** | **High:** Zero change to existing weekly `.md` discovery output format or argument-free Task Scheduler command. | **Moderate:** Produces JSON + audit JSON + safeguarded Markdown alongside checkpoint; legacy single Markdown prompt replaced when `--structured` is set. |
| **Research Safeguards** | Basic prompt instructions + GDELT checkpointing; no automated provenance locking, no 4-tier guardrail enforcement, no JSON accounting invariant. | **Strong:** Full `candidate_id` locking, `Verified` Stage-1 prohibition, 4-tier relevance guardrails, narrative contradiction flags, zero-discard accounting. |
| **Cost & Pricing Risk** | Single unstructured request; relies on Gemini account tier/quota without token-cost ceiling in `pricing.json`. | Strict `pricing.json` ceiling enforcement; requires either adding verified Gemini rates to `pricing.json` or explicitly passing `--allow-unknown-pricing` (which triggers warning & still uses API quota/billing). |
| **Failure Recovery** | Raw GDELT checkpoint is still saved first (`exit 4` on Gemini error preserves collection). With 1 request, whole weekly report is all-or-nothing. | Batched execution saves per-batch `batch_XX_raw.json` files and explicitly logs `completed_batches` vs `unprocessed_batches`; halted batches leave zero discarded candidates, though partial runs exit non-zero (`4`, `5`, or `6`). |
| **Recommendation Context** | Safest immediate post-deployment default to preserve continuity of existing weekly workflow. | Ideal once user verifies Gemini model pricing/quota and completes Stage C structured smoke test. |

---

## 7. Rollback Criteria & Recovery Procedures

### Trigger Rollback Immediately If Any Occurs:
- Unexpected modification, overwrite, or loss of `01_Sources/`, `02_Raw_Data/`, `03_Academic_Literature/`, `05_Analysis/`, or `automation/.env`.
- Any API secret appears unmasked in logs, JSON, Markdown, or CSV outputs.
- Automated retries exceed `1` attempt on paid LLM endpoints or automatic cross-provider fallback occurs.
- `accounting_check_passed == False` or Stage 1 outputs contain `"Verified"`.
- Windows Scheduled Task fails due to missing dependencies or incompatible CLI arguments.

### Recovery Procedure
1. Disable or pause scheduled task if actively failing (`Disable-ScheduledTask -TaskName "OSINT Gemini Weekly Research"`).
2. Restore baseline code cleanly in Git (`git checkout fce5216d0d989ea7b926c0031005e9f30bbf017a` or revert merge commit on `main`) or extract verified files from `<LOCAL_BACKUP_ROOT>/automation_pre_deploy_*.zip` after confirming SHA-256 checksums.
3. Re-run `python -B automation/run_mistral_research.py --self-test` and inspect `automation/.venv` imports to confirm healthy recovery.
4. Preserve failed `logs/` and `batches_*` outputs for offline post-mortem debugging without triggering additional paid API retries.
