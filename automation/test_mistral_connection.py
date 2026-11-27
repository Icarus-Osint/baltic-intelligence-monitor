"""Minimal single-request Mistral API connectivity test.

Reads MISTRAL_API_KEY from automation/.env without exposing it, delegates a
single zero-retry request to MistralProvider, and prints HTTP status, model,
response text, and token usage.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

AUTOMATION_DIR = Path(__file__).resolve().parent
if str(AUTOMATION_DIR) not in sys.path:
    sys.path.insert(0, str(AUTOMATION_DIR))

from osint_agent import load_settings, redact_text  # noqa: E402
from osint_agent.providers.base import ProviderRequest  # noqa: E402
from osint_agent.providers.mistral import MistralProvider  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ENV_FILE = AUTOMATION_DIR / ".env"
SETTINGS = load_settings(AUTOMATION_DIR)
ENDPOINT = SETTINGS.mistral_endpoint
REQUESTED_MODEL = "ministral-3b-latest"
TEST_PROMPT = "Reply with exactly: MISTRAL_OK"
MAX_TOKENS = 16


def redact(text: str, secret: str = "") -> str:
    return redact_text(text, [secret] if secret else ())


def main() -> int:
    if not ENV_FILE.exists():
        print(f"ERROR: Missing environment file at {ENV_FILE}")
        return 2

    load_dotenv(ENV_FILE)
    api_key = os.getenv("MISTRAL_API_KEY", "").strip()
    if not api_key or api_key.startswith("PASTE_YOUR_"):
        print("ERROR: MISTRAL_API_KEY is missing or empty in automation/.env")
        return 2

    provider = MistralProvider(
        api_key=api_key,
        settings=SETTINGS,
        endpoint=ENDPOINT,
        timeout_sec=30.0,
        allow_env_lookup=False,
    )
    resp = provider.complete(
        ProviderRequest(
            model=REQUESTED_MODEL,
            messages=[{"role": "user", "content": TEST_PROMPT}],
            max_tokens=MAX_TOKENS,
            structured=False,
            temperature=0,
        )
    )
    if resp.http_status == 0 or resp.http_status is None:
        print("HTTP_STATUS: CONNECTION_ERROR")
        print(f"REQUESTED_MODEL: {REQUESTED_MODEL}")
        print(f"ERROR: {redact(resp.error, api_key)}")
        return 1

    print(f"HTTP_STATUS: {resp.http_status}")
    print(f"REQUESTED_MODEL: {REQUESTED_MODEL}")

    if resp.ok and resp.http_status == 200:
        print(f"ACTUAL_MODEL: {resp.actual_model}")
        print(f"RESPONSE_TEXT: {resp.raw_text}")
        print(f"PROMPT_TOKENS: {resp.prompt_tokens if resp.prompt_tokens is not None else 'N/A'}")
        print(f"COMPLETION_TOKENS: {resp.completion_tokens if resp.completion_tokens is not None else 'N/A'}")
        print(f"TOTAL_TOKENS: {resp.total_tokens if resp.total_tokens is not None else 'N/A'}")
        return 0

    print(f"ERROR_BODY: {redact(resp.error, api_key)}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
