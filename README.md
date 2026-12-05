# Baltic Intelligence Monitor

[![Offline OSINT Verification CI](https://github.com/Icarus-Osint/baltic-intelligence-monitor/actions/workflows/offline-ci.yml/badge.svg)](https://github.com/Icarus-Osint/baltic-intelligence-monitor/actions/workflows/offline-ci.yml)
[![Security CI](https://github.com/Icarus-Osint/baltic-intelligence-monitor/actions/workflows/security.yml/badge.svg)](https://github.com/Icarus-Osint/baltic-intelligence-monitor/actions/workflows/security.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

A modular, offline-testable Python research toolkit for **preliminary, Stage 1 discovery and structured triage of public-source news** covering the Baltic states (Estonia, Latvia, Lithuania) and the wider Eurasian security context (Russia, Ukraine, regional actors).

Built as a personal open-source intelligence (OSINT) and geopolitical research automation project, it **helps an analyst collect, ground, and organize candidate sources efficiently—it does not verify facts independently and never replaces human analyst judgment**.

> **Epistemic Boundary:** Every output produced by this toolkit is a *preliminary, Stage 1* candidate triage result. A successful HTTP response, a language-model classification, or a passing CSV schema check is **not** independent factual verification. Final verification always requires independent human inspection of primary sources.

---

## 1. Research Objectives & Practical Use Cases

Manual weekly media monitoring across Baltic and Eastern European multilingual outlets is time-consuming and prone to omitted sources or inconsistent citation tracking. This toolkit addresses that workflow for:

- **OSINT Analysts & Geopolitical Researchers:** Collecting weekly structured candidate sets across configurable query categories (`Estonia`, `Latvia`, `Lithuania`, `Russia`, `Ukraine`, regional security, de-Russification/language policy).
- **Preliminary Multilingual Media Triage:** Applying deterministic geographic grounding patterns across 9 languages without trusting unconstrained LLM summaries.
- **Reproducible Offline Experimentation:** Replaying saved historical responses (`--replay-json`) and running conservative budget dry runs (`--dry-run`) without incurring live API charges.

---

## 2. Key Features

- **GDELT DOC 2.0 Collection & Page Metadata Inspection:** Deduplicates URLs, tracks explicit `coverage_gaps` on HTTP `429` rate limits, and saves atomic JSON checkpoints with stable `C001…` candidate IDs.
- **Mistral-Only Production Analysis with Strict Guardrails:** Uses `mistral-small-latest` (zero automatic transport retries, zero automatic provider fallback; archival `gemini.py` adapter preserved offline only).
- **Deterministic Post-Model Validation & Zero-Discard Accounting:** Every record is validated for candidate IDs, URL provenance, multilingual geographic support, dates, relevance tier, and narrative consistency; unsupported records are **quarantined, never silently dropped**.
- **SSRF / DNS-Rebinding Hardened HTTP Inspection:** Public-network page fetcher binds outbound TCP sockets to pre-validated IPv4/IPv6 public addresses (`_PinnedPublicHTTPAdapter`), disables env proxies (`trust_env=False`), fails closed on DNS errors, strips sensitive headers (`Authorization`, `Proxy-Authorization`, `Cookie`) on cross-origin redirects, and preserves full TLS SNI/certificate verification.
- **Pre-Execution Cost Ceilings & Execution Locking:** Worst-case token estimation (`--max-total-cost`), persistent weekly budget ledger, and exclusive file lock outside source control.
- **Schema & Formula-Safe Reporting:** Structured JSON, audit JSON, Markdown reports, and 15-column CSV QA validation (`validate_osint_csv.py`).

---

## 3. Architecture & Technology Stack

```mermaid
flowchart TD
    G["Public GDELT DOC 2.0 API & Target URLs"] --> C["Collect & Page Pre-Inspection (gdelt_collector.py, SSRF-pinned http_client.py)"]
    C --> CP["Atomic Candidate Checkpoint JSON (Stable C001.. IDs + coverage_gaps)"]
    CP --> A["Batch Analysis Adapter (providers/mistral.py active; providers/gemini.py archival)"]
    A --> V["Deterministic Guardrails & Provenance Validator (validation/)"]
    V -->|Valid Stage 1| EX["Structured JSON, Audit JSON, Markdown & 15-Col CSV"]
    V -->|Unsupported Claim| Q["Quarantined Bucket (Zero-Discard Accounting)"]
    EX --> QA["Offline CSV QA & Cross-Format Integrity Check (validate_osint_csv.py)"]
```

Modular packages under `automation/osint_agent/` (`config`, `http_client`, `gdelt_collector`, `providers/`, `validation/`, `export/`, `pipeline/`, `budget_ledger`) keep provider authentication, request construction, parsing, and error handling independent behind a narrow contract; collection, CSV QA, and the Mistral adapter run without `google-genai` installed.

### Technology Stack

| Layer | Technologies |
|---|---|
| Language & Runtime | Python `>=3.12` (CI tested on `3.12` and `3.13`; local dev validated on `3.15`) |
| Core Dependencies (`requirements-core.txt`) | `requests`, `urllib3`, `beautifulsoup4`, `python-dotenv`, `tzdata` |
| Active LLM Provider | Mistral Chat Completions API via explicit HTTP policy (zero SDK lock-in) |
| Testing & QA | Built-in `unittest` (120 offline tests, socket-blocked), standalone CSV/audit QA CLI |
| Security CI | Gitleaks `8.30.1` (SHA-256 verified), Bandit `1.9.4`, pip-audit `2.10.1` |

---

## 4. Repository Structure

```text
baltic-intelligence-monitor/
├── .github/workflows/
│   ├── offline-ci.yml            # 4-matrix offline regression + CSV QA (Ubuntu/Windows, Py 3.12/3.13)
│   └── security.yml              # Gitleaks 8.30.1, Bandit 1.9.4, pip-audit 2.10.1
├── .gitleaksignore               # Exact fingerprints for 2 synthetic unit-test fixtures only
├── .gitignore                    # Restrictive default-deny allowlist
├── CONTRIBUTING.md
├── LICENSE                       # MIT License
├── README.md
├── SECURITY.md
└── automation/
    ├── config/                   # External JSON query, guardrail, and pricing configs (zero secrets)
    ├── osint_agent/
    │   ├── export/               # JSON, Markdown, and 15-column CSV QA modules
    │   ├── pipeline/             # Collect, analyze, and self-test stages
    │   ├── providers/            # Independent Mistral (active) and Gemini (archival) adapters
    │   ├── validation/           # Accounting, multilingual guardrails, and provenance checks
    │   ├── budget_ledger.py      # Weekly cost ledger and concurrent execution lock
    │   ├── config.py             # Settings loader and canonical Mistral production profile
    │   ├── deduplicator.py       # URL normalization and deduplication
    │   ├── gdelt_collector.py    # GDELT DOC 2.0 collection + bounded page inspection
    │   └── http_client.py        # SSRF-pinned HTTP client and policy enforcement
    ├── tests/
    │   ├── fixtures/             # Sanitized offline JSON/CSV/Markdown test fixtures
    │   └── test_*.py             # 120 offline unit, integration, and security tests
    ├── .env.example              # Safe placeholder environment template
    ├── collect_osint_sources.py
    ├── requirements-core.txt     # Minimal Mistral/GDELT runtime dependencies
    ├── run_mistral_research.py   # Primary safeguarded batch workflow CLI
    └── validate_osint_csv.py     # Standalone CSV & provenance QA CLI
```

---

## 5. Installation & Safe Configuration

### Local Setup (Zero Secrets Required for Offline Use)

```powershell
# Windows PowerShell
cd automation
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-core.txt
```

```bash
# Linux / macOS
cd automation
python3 -m venv .venv
./.venv/bin/python -m pip install -r requirements-core.txt
```

### Safe Configuration (Optional Live Runs Only)

1. Copy [`automation/.env.example`](automation/.env.example) to `automation/.env` (**never commit `.env`**).
2. Replace `PASTE_YOUR_MISTRAL_API_KEY_HERE` locally if running live Mistral batches; leave `GEMINI_API_KEY` as a placeholder (`google-genai` is not required).
3. Configure provider-side spending caps in addition to the local `--max-total-cost` guard (default `0.10` USD).

---

## 6. Offline replay and testing (Usage Examples with Synthetic Data)

All commands below run **100% offline** with zero API keys and zero API costs:

```bash
# 1. Inspect canonical production configuration
python -B automation/run_mistral_research.py --print-production-profile

# 2. Run built-in adversarial safeguard self-test
python -B automation/run_mistral_research.py --self-test

# 3. Run the full 120-test offline regression & SSRF security suite
python -B -m unittest discover -s automation/tests -t automation -v

# 4. Run CSV QA against bundled synthetic fixtures
python -B automation/validate_osint_csv.py \
  --csv automation/tests/fixtures/sanitized_weekly_sources.csv \
  --inventory-json automation/tests/fixtures/sanitized_gdelt_77.json

# 5. Offline dry run and replay using bundled sanitized fixtures (0 network calls)
python -B automation/run_mistral_research.py \
  --candidates-json automation/tests/fixtures/sanitized_sample_8.json \
  --dry-run
```

---

## 7. Research methodology & Verification Principles

1. **Public sources only:** Queries GDELT metadata and publicly reachable web pages; never evades logins, paywalls, or HTTP `403`/WAF protections.
2. **Two-stage separation:** Automated Stage 1 runs may output only `Partially verified` (HTTP reachable with extracted text) or `Not verified`. The `Verified` status is blocked in automated output and reserved strictly for documented manual reconciliation.
3. **Multilingual validation:** Hand-curated alias and inflection checks across 9 languages (`English`, `Estonian`, `Latvian`, `Lithuanian`, `Russian`, `Ukrainian`, `Polish`, `Slovak`, `Turkish`), including institutional disambiguation (e.g., Estonia's *Riigikogu* vs. *Riigikohus*), with negative regression tests preventing false-positive loosening.
4. **Provenance and source integrity:** The LLM never generates or rewrites URLs (referencing only `candidate_id`s joined back to the saved checkpoint), raw batch responses are archived prior to validation, and GDELT `seendate` is never accepted as a publication or event date.

---

## 8. Privacy, Budget management & Automated quality assurance

* **Budget management:** Hard per-run cost ceiling (`--max-total-cost`, default `0.10` USD) checked against worst-case pre-execution estimates alongside a persistent weekly spending ledger and exclusive execution lock stored outside source control. Costs are calculated from published list prices and reported token counts; they **do not guarantee the final provider invoice**, so a provider-side spending limit is recommended.
* **Connection-Level SSRF Protection:** Outbound page inspection resolves DNS once, rejects loopback/private/link-local/CGNAT/mapped IPv6/metadata targets (failing closed on DNS errors), binds TCP sockets directly to the validated IP(s), disables environment proxies, and strips sensitive headers across origin redirects.
* **Secret Redaction & Hygiene:** Logs and exception tracebacks scrub credentials; `.gitignore` uses a strict default-deny allowlist blocking `.env`, raw exports, logs, and local runtime state.
* **Automated quality assurance & Offline CI (`.github/workflows/offline-ci.yml`):** Executes on Ubuntu and Windows (`Python 3.12` and `3.13`) using core dependencies only (`google-genai` absent), verifying `--self-test`, all `120` unit tests, and `validate_osint_csv.py`. A passing QA check means structurally well-formed and consistent, not independently verified true.
* **Security CI (`.github/workflows/security.yml`):** Runs standalone SHA-256-verified `Gitleaks 8.30.1` across full Git history and working tree (`--redact`), `Bandit 1.9.4` (Medium/High fail-gate on production code), and `pip-audit 2.10.1` on both `requirements-core.txt` and resolved transitive dependencies. Exact fingerprint exceptions in [`.gitleaksignore`](.gitleaksignore) apply exclusively to 2 confirmed synthetic test-fixture strings (`dummy_secret`, `m_secret`).

---

## 9. Limitations

* GDELT DOC 2.0 is a news index rather than a complete archive; `HTTP 429` rate limits create explicit `coverage_gaps` instead of silent gaps.
* Page inspection caps the number of fetched pages per run; uninspected items are triaged on headline metadata only and flagged accordingly.
* LLM classifications can still be wrong or inconsistent (in a historical 12-candidate pilot, deterministic guardrails quarantined 4 records due to unsupported or empty geographic claims).
* Cost calculations rely on published pricing tables and reported token metadata; they are estimates and **do not guarantee the final provider invoice**.
* SSRF connection pinning tests use mocked DNS (`socket.getaddrinfo`) and mocked socket/TLS layers offline rather than live internal targets.

---

## 10. License & Third-Party Rights

This project's original software and documentation are released under the **MIT License** ([`LICENSE`](LICENSE)).

> **Third-Party Content Notice:** The MIT License applies **only** to the original source code, configuration templates, synthetic test fixtures, and documentation in this repository. It does **not** grant any license or rights to third-party news articles, external GDELT data, external APIs (`Mistral`, `Google`), institutional names, logos, or private research materials.

---

## 11. Ethical principles, Responsible Use & Transparency

* **Ethical principles & Responsible Use:** Operate only against publicly accessible sources, honor rate limits and `Retry-After` instructions, collect article metadata/excerpts rather than personal data on private individuals, and treat retrieved third-party text as untrusted data (mitigating prompt injection).
* **AI-Assisted Development Disclosure:** Components of this toolkit, refactoring phases, test harnesses, and documentation were developed iteratively with AI coding-assistant support under human specification, security review, and deterministic offline verification.

---

## 12. Author, Maintainer & Citation

* **Author & Maintainer:** **Erdem Dönmezkuş (ICARUS)** — project initiator and maintainer responsible for the research problem formulation, methodological guardrails, verification criteria, and ongoing maintenance.
* **GitHub:** [https://github.com/Icarus-Osint](https://github.com/Icarus-Osint)
* **LinkedIn:** [https://www.linkedin.com/in/erdem-donmezkus3423a/](https://www.linkedin.com/in/erdem-donmezkus3423a/)
* **Citation:** Formal citation metadata is provided in [`CITATION.cff`](CITATION.cff) (CFF `1.2.0`), accessible via GitHub's **"Cite this repository"** panel. If referencing this project in academic or analytical work, please cite it using the repository metadata (`v1.0.0`) and retain the distinction between automated Stage 1 triage outputs and manual human verification.
