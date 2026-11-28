# Baltic Intelligence Monitor

A small, offline-testable Python toolkit for **preliminary discovery and triage of public-source news and documents** about the Baltic states (Estonia, Latvia, Lithuania) and the wider Eurasian security context (Russia, Ukraine, Belarus, regional actors).

It was built to support a personal academic research workflow. It **helps an analyst find and organise candidate sources faster; it does not verify facts and it does not replace the analyst.**

> **Important:** every output of the automated pipeline is a *preliminary, Stage 1* result. A successful HTTP response, a language-model classification, or a passing CSV quality check is **not** independent factual verification. Final verification is always a separate, manual step.

---

## 1. What it does

| Stage | What happens | Where |
|---|---|---|
| 1. Collect | Queries the public GDELT DOC 2.0 API per research category, deduplicates URLs, optionally reads page metadata, and saves an atomic JSON checkpoint with stable `C001…` candidate IDs and explicit `coverage_gaps` | `automation/collect_osint_sources.py`, `osint_agent/pipeline/collect.py` |
| 2. Analyse | Sends candidates in small batches to one LLM provider (**Mistral** is the only active provider) and asks for structured JSON classifications | `automation/run_mistral_research.py`, `osint_agent/pipeline/analyze.py` |
| 3. Validate | Deterministic guardrails re-check every model record: candidate IDs, URLs, geography, dates, relevance tier, narrative consistency; failing records are **quarantined, never dropped** | `osint_agent/validation/` |
| 4. Report | Writes structured JSON, audit JSON and Markdown; a separate validator checks the final 15-column CSV | `osint_agent/export/`, `automation/validate_osint_csv.py` |

Regional focus: Estonia, Latvia and Lithuania are the core; Russia, Ukraine and regional actors (e.g. Poland, Nordic states, Belarus) are searched as context. Query categories live in `automation/config/queries.json` and can be edited without touching Python.

## 2. Research methodology

* **Public sources only.** GDELT metadata and publicly reachable web pages. No logins, no paywall circumvention, no scraping of private data, and no bypassing of HTTP 403/WAF blocks.
* **Two-stage separation.** Stage 1 (automated) may only mark a record `Partially verified` (page reachable and text extracted) or `Not verified`. The label `Verified` is forbidden in automated output and can only be produced after documented manual reconciliation.
* **Evidence over assumption.** If a model names a country that the title or extracted page text does not support, or simply repeats the publisher's country, that claim is quarantined with a recorded reason.
* **Dates are not guessed.** GDELT "seen" dates are never accepted as publication or event dates.
* **Zero-discard accounting.** Every input candidate must end up in exactly one bucket: validated, quarantined, or unprocessed. The run fails an integrity check if the numbers do not add up.

## 3. Architecture

```text
GDELT ──> collect ──> checkpoint JSON ──> analyze (provider adapter) ──> validate ──> JSON / Markdown / CSV QA
                                              │
                           providers/mistral.py  (active, HTTP, zero retries)
                           providers/gemini.py   (optional, archival, not used in production)
```

* **Modular packages** (`automation/osint_agent/`): `config`, `http_client`, `gdelt_collector`, `providers/`, `validation/`, `export/`, `pipeline/`, `budget_ledger`.
* **Independent API adapters.** Each provider handles its own authentication, request building, response parsing, token-usage extraction and error handling behind a small shared contract. Collection, CSV QA and the Mistral adapter run **without** the Gemini SDK installed.
* **Configuration outside code.** Queries, guardrails and pricing are JSON files validated at start-up; API keys are rejected if they appear in them.

## 4. Multilingual validation

Geographic grounding uses hand-curated alias and inflection patterns for English, Estonian, Latvian, Lithuanian, Russian, Ukrainian, Polish, Slovak and Turkish names of the three Baltic states and some of their institutions and cities (for example the distinction between Estonia's parliament, *Riigikogu*, and Supreme Court, *Riigikohus*). These lists are **not exhaustive**; they were extended case by case after reviewing false positives, and negative tests make sure that loosening a pattern does not let unsupported claims through.

## 5. Provenance and source integrity

* The model never sees or returns URLs. It refers to `candidate_id`s and the program restores the original URL, final URL, title, language and publisher from the saved checkpoint, so URLs cannot be invented or altered.
* Tracking parameters are removed only for *comparison*; original URLs are preserved verbatim.
* Raw per-batch model responses are saved before validation so every decision can be audited later.
* Secrets are redacted from logs and tracebacks.

## 6. Budget management

* Hard per-run cost ceiling (`--max-total-cost`, default `0.10` USD) checked against a **worst-case** estimate *before* each request.
* A local, persistent **weekly spending ledger** and an **exclusive execution lock** (stored outside the repository) prevent concurrent paid runs, block automatic resubmission of an identical batch in the same week, count interrupted requests conservatively, and fail closed if the ledger is missing or corrupt.
* **Zero automatic retries and zero automatic provider fallback.**
* Costs are *calculated from published list prices and reported token counts*. They are estimates and **do not guarantee the final provider invoice**; a provider-side spending limit is still recommended.

## 7. Offline replay and testing

* `--dry-run` computes batches and worst-case cost without any network call.
* `--replay-json` re-validates a saved model response locally, so validation changes can be tested against real historical responses at zero cost.
* The unit-test suite (100+ tests) blocks network sockets, uses only sanitized fixtures, and runs with no API credentials.
* `python -B automation/run_mistral_research.py --self-test` runs adversarial checks of the safeguards.

## 8. Automated quality assurance

* A 15-column CSV validator checks schema, encoding, dates, duplicate/normalised URLs, formula-injection cells and verification-status consistency.
* A cross-format checker compares checkpoint, structured JSON, audit JSON, Markdown and CSV.
* **A passing QA result means "consistent and well-formed", not "true".**
* GitHub Actions workflow `.github/workflows/offline-ci.yml` runs the self-test, the full offline suite and CSV QA on Ubuntu and Windows (Python 3.12 and 3.13) using core dependencies only, read-only permissions, and no secrets.

## 9. Getting started (Windows PowerShell)

```powershell
cd automation
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-core.txt

# Offline checks (no API key, no network, no cost)
.\.venv\Scripts\python.exe -B run_mistral_research.py --self-test
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -t .
.\.venv\Scripts\python.exe -B run_mistral_research.py --print-production-profile
```

Live runs need your own `automation/.env` (copy `.env.example`; never commit it) and are deliberately gated: the helper `run_now.bat` defaults to an offline dry run and asks for an explicit confirmation before any paid call. Full details: [`automation/README.md`](automation/README.md) and [`automation/DEPLOYMENT_AND_ACCEPTANCE_PLAN.md`](automation/DEPLOYMENT_AND_ACCEPTANCE_PLAN.md).

## 10. Limitations

* GDELT is an index, not a complete record of the news; rate limiting (HTTP 429) can leave **coverage gaps**, which are recorded but not silently filled.
* Page inspection is limited to a fixed number of pages; uninspected candidates are classified from the headline alone and are flagged accordingly.
* LLM output can be wrong or inconsistent. In a 12-candidate pilot, 4 candidates were quarantined by the guardrails because the model's geographic claims were unsupported or empty. Guardrails can also produce false positives, especially for languages and inflections not yet covered.
* Alias lists, regular expressions and relevance heuristics are tuned to one research question and are not a general-purpose classifier.
* Cost figures are estimates (see section 6).
* The tool automates *discovery and triage* only. Source reliability, context, and the truth of claims must be assessed by a human using primary sources.
* No licence file is included yet; all rights are reserved unless stated otherwise.

## 11. Ethical principles

* Use public, lawfully accessible information only.
* Respect server rate limits and `Retry-After` instructions; never evade blocks.
* Collect article metadata and short excerpts for analysis, not personal data about private individuals.
* Treat all third-party text as untrusted data (including possible prompt-injection text); it is never executed as instructions.
* Be transparent about what is automated, what is estimated, and what is verified.
* Keep credentials, raw research data and unpublished academic material out of the repository.
