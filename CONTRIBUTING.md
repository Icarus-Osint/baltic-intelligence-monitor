# Contributing

Thank you for your interest in **Baltic Intelligence Monitor**, a personal open-source-intelligence (OSINT) and geopolitical research automation toolkit.

## Core Project Rules

1. **Offline-first & zero hidden costs:** All tests and PR checks must pass completely offline with mocked network sockets, zero API keys, and zero paid API calls.
2. **Preserve safety & verification invariants:**
   - Do not weaken `validate_and_resolve_public_http_url()` or connection-level SSRF IP pinning in `automation/osint_agent/http_client.py`.
   - Do not re-enable hidden HTTP retries or automatic provider fallback (`mistral_max_retries` must remain `0`).
   - Do not allow Stage 1 automation to output `Verified`; factual verification remains a manual analyst step.
   - Do not drop failing model records silently; validation failures must remain quarantined with explicit audit reasons.
3. **Strict data & secret hygiene:**
   - Never commit `.env` files, real API keys, operational logs, raw collected news exports, or unpublished academic material.
   - Use only synthetic fixtures and placeholder strings (and keep tests compatible with `automation/requirements-core.txt`, without requiring `google-genai`).

## Running Checks Before Opening a Pull Request

From the `automation/` directory (Windows PowerShell or Linux/macOS Bash):

```bash
python -B run_mistral_research.py --self-test
python -B -m unittest discover -s tests -t . -v
python -B validate_osint_csv.py --csv tests/fixtures/sanitized_weekly_sources.csv --inventory-json tests/fixtures/sanitized_gdelt_77.json
```

If modifying Python code, also ensure `Bandit` (Medium/High clean) and `Gitleaks` checks pass without introducing unredacted secrets or insecure defaults.
