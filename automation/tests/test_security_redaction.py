"""Targeted Phase 1 security tests for centralized secret redaction and placeholder configs."""

from __future__ import annotations

import logging
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

from osint_agent.config import load_env_secret
from osint_agent.logging_utils import (
    SecretRedactingFilter,
    configure_logging,
    log_exception_redacted,
    redact_text,
)
from tests.helpers import AUTOMATION_DIR, OfflineTestCase


class SecurityRedactionTests(OfflineTestCase):
    def test_ordinary_log_messages_and_auth_headers_are_redacted(self) -> None:
        dummy_gemini = "DUMMY_GEMINI_SECRET_4242"
        dummy_mistral = "DUMMY_MISTRAL_SECRET_8484"
        log_dir = self.tmp_dir / "logs"

        log_file, redactor = configure_logging(
            log_dir, "sec_test", ZoneInfo("Europe/Istanbul"), secrets=[dummy_gemini], force=True
        )
        redactor.add_secret(dummy_mistral)

        logger = logging.getLogger("osint.security.test")
        logger.info("Connecting with key=%s and secondary=%s", dummy_gemini, dummy_mistral)
        logger.warning("Request headers={'Authorization': 'Bearer %s', 'x-goog-api-key': '%s'}", dummy_mistral, dummy_gemini)
        logger.error("Direct header Authorization: Bearer some_inline_bearer_secret_999")
        logger.error("Pattern tokens: AIzaDummyGoogleKey1234567890 and sk-DummyOpenAiKey1234567890")
        logging.shutdown()

        log_text = log_file.read_text(encoding="utf-8")
        for forbidden in (
            dummy_gemini,
            dummy_mistral,
            "some_inline_bearer_secret_999",
            "AIzaDummyGoogleKey1234567890",
            "sk-DummyOpenAiKey1234567890",
        ):
            self.assertNotIn(forbidden, log_text)
        self.assertGreaterEqual(log_text.count("[REDACTED]"), 5)

    def test_formatted_exceptions_tracebacks_and_nested_exceptions_redacted(self) -> None:
        dummy_secret = "DUMMY_CHAINED_SECRET_5150"
        log_dir = self.tmp_dir / "logs"
        log_file, _ = configure_logging(
            log_dir, "exc_test", ZoneInfo("Europe/Istanbul"), secrets=[dummy_secret], force=True
        )
        logger = logging.getLogger("osint.exc.test")

        try:
            try:
                # Raise inner exception with dummy secret embedded in header text
                raise ValueError(f"Inner failure: Authorization: Bearer {dummy_secret}")
            except ValueError as inner_exc:
                raise RuntimeError(f"Outer wrapper carrying secret={dummy_secret}") from inner_exc
        except RuntimeError as outer_exc:
            # 1) Test Filter scrubbing logger.exception(...)
            logger.exception("Handler caught formatted exc: %s", f"msg={dummy_secret}")
            # 2) Test explicit log_exception_redacted helper
            log_exception_redacted(logger, f"Explicit logger helper: {outer_exc}", outer_exc, secrets=[dummy_secret])

        logging.shutdown()
        log_text = log_file.read_text(encoding="utf-8")
        self.assertNotIn(dummy_secret, log_text)
        self.assertIn("Inner failure", log_text)
        self.assertIn("Outer wrapper", log_text)
        self.assertIn("[REDACTED]", log_text)

    def test_redact_text_preserves_clean_urls_and_removes_query_keys(self) -> None:
        clean_url = "https://eur-lex.europa.eu/legal-content/EN/TXT/HTML/?uri=CELEX:32023R0429"
        self.assertEqual(redact_text(clean_url), clean_url)
        dirty_url = "https://generativelanguage.googleapis.com/v1beta/models?key=DUMMY_URL_KEY_99"
        scrubbed = redact_text(dirty_url)
        self.assertNotIn("DUMMY_URL_KEY_99", scrubbed)
        self.assertIn("key=[REDACTED]", scrubbed)

    def test_env_example_contains_placeholders_only_and_is_rejected_as_secret(self) -> None:
        env_example = AUTOMATION_DIR / ".env.example"
        self.assertTrue(env_example.exists())
        text = env_example.read_text(encoding="utf-8")
        self.assertIn("GEMINI_API_KEY=PASTE_YOUR_GEMINI_API_KEY_HERE", text)
        self.assertIn("MISTRAL_API_KEY=PASTE_YOUR_MISTRAL_API_KEY_HERE", text)
        self.assertIn("GDELT_REQUEST_INTERVAL_SEC=5.5", text)

        loaded = {}
        val = load_env_secret("MISTRAL_API_KEY", env_file=env_example, load_dotenv_fn=lambda p: loaded.setdefault("path", p) or False)
        self.assertEqual(loaded.get("path"), env_example)
        self.assertEqual(load_env_secret("NONEXISTENT_KEY_PLACEHOLDER", env_file=None), "")
        temp_placeholder_env = self.tmp_dir / ".env.placeholder"
        temp_placeholder_env.write_text("DUMMY_PH_VAR=PASTE_YOUR_KEY_HERE\n", encoding="utf-8")
        # Even if env var holds placeholder prefix, load_env_secret returns ""
        from unittest import mock
        import os

        with mock.patch.dict(os.environ, {"DUMMY_PH_VAR": "PASTE_YOUR_KEY_HERE"}, clear=False):
            self.assertEqual(load_env_secret("DUMMY_PH_VAR", env_file=temp_placeholder_env), "")


if __name__ == "__main__":
    unittest.main()
