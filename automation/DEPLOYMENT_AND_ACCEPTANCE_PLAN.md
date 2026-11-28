# Deployment & Controlled Live Acceptance Plan (Mistral-Only Production Architecture — Planning Only)

> **Status (Phase 6 / 6.1):** Mistral-only operational production cutover is **complete on local `main`**. `OSINT Gemini Weekly Research` is **Disabled** (unresolved Google API billing issues), `OSINT Mistral Weekly Research` is **Ready** for Saturdays `09:00` local time, and Phase 6.1 adds a persistent out-of-repo weekly spending ledger, exclusive execution lock, safe helper scripts, safe rollback procedures, and offline GitHub Actions CI. **Gemini must stay Disabled even during rollback.**

---

## 0. Final Mistral-Only Production Profile & Weekly Workflow

- **Sole Active Proposed LLM Provider:** `MistralProvider` (`mistral-small-latest`, zero automatic retries, zero fallback to Gemini).
- **Proposed Dependency Profile:** `automation/requirements-core.txt` (`python-dotenv`, `requests`, `beautifulsoup4`, `tzdata` — does NOT require `google-genai` or `GEMINI_API_KEY`).
- **Proposed Weekly Operational Workflow (7 Stages):**
  1. Collect weekly GDELT candidates (`collect_osint_sources.py` logic / `collect_gdelt_categories` + bounded page metadata inspection).
  2. Atomically save raw candidate checkpoint (`gdelt_candidates_YYYY-MM-DD.json` preserving `coverage_gaps` & `candidate_id`s).
  3. Run structured preliminary analysis via Mistral (`mistral-small-latest`, batch size `6`, `--max-tokens 4500`, `--max-total-cost 0.10`, `--stop-on-critical-provenance`).
  4. Enforce shared validation engine (quarantine unsupported geographic/publisher-country claims, reject unverified GDELT seen dates as `event_date`, align downgraded relevance explanations, ban Stage-1 `Verified`).
  5. Export atomic Structured JSON, Audit JSON, and Markdown deliverables into `02_Raw_Data/Mistral_Inbox/` with raw per-batch archives.
  6. Perform independent Antigravity primary source verification and reconciliation (`Verification_Status` + traceable `reconciliation_evidence`).
  7. Generate and validate final 15-column UTF-8 BOM CSV (`weekly_sources_YYYY-MM-DD.csv`) via `validate_osint_csv.py`, verifying cross-format consistency before archiving weekly deliverables.

### Windows Scheduled Task Migration Plan (Planning Only — Not Executed)
- **Current Task:** `OSINT Gemini Weekly Research` (Saturday `09:00` local time, runs `run_gemini_research.py`, State `Ready`).
- **Proposed Replacement Task:** `OSINT Mistral Weekly Research` (same Saturday `09:00` weekly trigger, `-ExecutionTimeLimit 04:00:00`).
- **Proposed Command:**
  `<PROJECT_ROOT>\automation\.venv\Scripts\python.exe -B <PROJECT_ROOT>\automation\run_mistral_research.py --structured --batch-size 6 --max-tokens 4500 --max-total-cost 0.10 --stop-on-critical-provenance`
- **Simultaneous Execution Prevention:** During approved Phase 6 cutover, export `OSINT Gemini Weekly Research` XML backup, disable/unregister the old Gemini task **before** registering `OSINT Mistral Weekly Research` (`MultipleInstances = IgnoreNew`) so both tasks can never execute concurrently.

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

## 6. Scheduled Task Decision Matrix (Mistral-Only Production Migration)

> **Decision Governance:** Do **NOT** change the Windows Scheduled Task automatically during Phase 5D. Execute cutover ONLY upon explicit Phase 6 deployment approval, replacing `OSINT Gemini Weekly Research` with `OSINT Mistral Weekly Research` so the two tasks never run simultaneously.

| Dimension | Legacy Gemini Task (Discontinued for Production) | Approved Proposed Mistral-Only Task (`OSINT Mistral Weekly Research`) |
|---|---|---|
| **Command & Profile** | `run_gemini_research.py` (unstructured legacy Markdown, requires `GEMINI_API_KEY` & `google-genai`) | `run_mistral_research.py --structured --batch-size 6 --max-tokens 4500 --max-total-cost 0.10 --stop-on-critical-provenance` (`requirements-core.txt`, `MISTRAL_API_KEY` only) |
| **Research Safeguards** | Basic prompt instructions only; discontinued due to unresolved Google API billing issues. | Full `candidate_id` locking, hard geo/publisher quarantine, GDELT date guard, Stage-1 `Verified` ban, zero-discard accounting. |
| **Cost & Retry Control** | No token budget cap in legacy mode; unresolved billing tier. | Verified `mistral-small-latest` pricing (`$0.15/$0.60`), strict `$0.10/week` cap, `0` automatic retries, `0` fallback to Gemini. |
| **Simultaneous Run Prevention** | N/A | Export XML backup and disable/unregister `OSINT Gemini Weekly Research` **before** registering `OSINT Mistral Weekly Research` (`MultipleInstances = IgnoreNew`). |

---

## 7. Rollback Criteria & Recovery Procedures

### Trigger Rollback Immediately If Any Occurs:
- Unexpected modification, overwrite, or loss of `01_Sources/`, `02_Raw_Data/`, `03_Academic_Literature/`, `05_Analysis/`, or `automation/.env`.
- Any API secret appears unmasked in logs, JSON, Markdown, or CSV outputs.
- Automated retries exceed `1` attempt on paid LLM endpoints or automatic cross-provider fallback occurs.
- `accounting_check_passed == False` or Stage 1 outputs contain `"Verified"`.
- Windows Scheduled Task fails due to missing dependencies or incompatible CLI arguments.

### Recovery Procedure (Non-Destructive — Preserves Research Workspace)
> **CRITICAL:** **NEVER** run `git reset --hard` or `git clean` inside the research workspace (`OSINT-Research`). **NEVER** re-enable `OSINT Gemini Weekly Research` during rollback because Google API billing issues remain unresolved. Preserve all research directories (`00_Rules/`, `01_Sources/`, `02_Raw_Data/`, `03_Academic_Literature/`, `05_Analysis/`), `automation/.env`, `logs/`, `batches_*`, and the out-of-repo runtime budget ledger.

1. Immediately disable the active scheduled task without reactivating Gemini:
   ```powershell
   Disable-ScheduledTask -TaskName "OSINT Mistral Weekly Research"
   Get-ScheduledTask -TaskName "OSINT Gemini Weekly Research", "OSINT Mistral Weekly Research" | Select-Object TaskName, State
   ```
   Confirm `OSINT Gemini Weekly Research` remains `Disabled` and verify zero active Python automation processes (`Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'"`).
2. Inspect and revert ONLY the offending merge commit safely (history-preserving, non-destructive):
   ```powershell
   git -C "<PROJECT_ROOT>" revert -m 1 <merge_commit_sha>
   ```
   Or restore ONLY tracked code files from the verified timestamped ZIP backup outside OneDrive after checking `SHA256SUMS.txt`.
3. Re-run offline verification (`python -B automation/run_mistral_research.py --self-test` and `unittest discover`) with network blocked to confirm healthy recovery.
4. Preserve failed `logs/`, `batches_*`, and `%LOCALAPPDATA%\OSINT-Research\runtime_budget\weekly_budget_ledger.json` for post-mortem audit without triggering additional paid API retries.
