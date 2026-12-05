# Security Policy

## Supported Scope

Security updates apply to the `main` branch of `Icarus-Osint/baltic-intelligence-monitor`.

This repository contains an offline-testable research automation toolkit and sanitized test fixtures. No hosted service, multi-tenant API, or public server infrastructure is operated by this project.

## Reporting a Vulnerability

Please report suspected security vulnerabilities responsibly through **GitHub Private Vulnerability Reporting** (`Security` -> `Advisories` -> `Report a vulnerability` on this repository).

Please do **not** open public GitHub issues for unpatched security bugs, and do **not** include live API keys, personal credentials, or private operational data in reports.

When submitting a report, please include:

- Affected file path(s) and function or component name.
- Clear description of the security boundary bypassed or failure mode observed.
- Safe, offline-reproducible proof of concept (never test against live third-party services or internal networks you do not own).

## Security Safeguards in Scope

- Connection-level SSRF and DNS-rebinding protections in `automation/osint_agent/http_client.py` (public IP pinning, DNS fail-closed behavior, proxy-env isolation, and cross-origin sensitive header stripping on redirects).
- Secret redaction across logs, tracebacks, and HTTP error outputs (`automation/osint_agent/logging_utils.py`).
- Strict cost-ceiling and concurrent paid-execution lock controls (`automation/osint_agent/budget_ledger.py`).
- Default-deny `.gitignore` allowlist and automated CI scanning (`Gitleaks`, `Bandit`, `pip-audit`).

## Non-Goals

- Bypassing external website rate limits (`HTTP 429`), `HTTP 403` / WAF restrictions, authentication gates, or paywalls.
- Replacing manual factual verification of news sources with automated model outputs.
