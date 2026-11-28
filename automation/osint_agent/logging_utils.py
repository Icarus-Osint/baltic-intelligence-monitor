"""Centralized secret-redacting logging utilities for OSINT automation."""

from __future__ import annotations

import logging
import re
import sys
import traceback
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

_AUTH_BEARER_RE = re.compile(r"(Authorization\s*[:=]\s*Bearer\s+)(?!\[REDACTED\])([^\s\"',;\}]+)", re.IGNORECASE)
_BEARER_TOKEN_RE = re.compile(r"(Bearer\s+)(?!\[REDACTED\]|\{)([^\s\"',;\}]{8,})", re.IGNORECASE)
_X_GOOG_KEY_RE = re.compile(r"(x-goog-api-key\s*[:=]\s*)(?!\[REDACTED\])([^\s\"',;\}]+)", re.IGNORECASE)
_GOOGLE_API_KEY_RE = re.compile(r"\bAIza[0-9A-Za-z_-]{15,}\b")
_SK_TOKEN_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b")
_URL_KEY_PARAM_RE = re.compile(r"([?&](?:api_?key|key)=)(?!\[REDACTED\])([^&\s\"'\)]+)", re.IGNORECASE)


def redact_text(text: str, secrets: Iterable[str] = ()) -> str:
    """Scrub registered secrets, Bearer headers, and token-like values from text."""
    if not text:
        return text
    scrubbed = str(text)
    cleaned_secrets = sorted(
        {str(s).strip() for s in secrets if s and str(s).strip()},
        key=len,
        reverse=True,
    )
    for secret in cleaned_secrets:
        if secret in scrubbed:
            scrubbed = scrubbed.replace(secret, "[REDACTED]")
    scrubbed = _AUTH_BEARER_RE.sub(r"\1[REDACTED]", scrubbed)
    scrubbed = _BEARER_TOKEN_RE.sub(r"\1[REDACTED]", scrubbed)
    scrubbed = _X_GOOG_KEY_RE.sub(r"\1[REDACTED]", scrubbed)
    scrubbed = _URL_KEY_PARAM_RE.sub(r"\1[REDACTED]", scrubbed)
    scrubbed = _GOOGLE_API_KEY_RE.sub("[REDACTED]", scrubbed)
    scrubbed = _SK_TOKEN_RE.sub("[REDACTED]", scrubbed)
    return scrubbed


class SecretRedactingFilter(logging.Filter):
    """Logging filter that scrubs secrets across messages, args, headers, and tracebacks."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._secrets: list[str] = []
        self.add_secrets(secrets)

    def add_secret(self, secret: str) -> None:
        s = (secret or "").strip()
        if s and s not in self._secrets:
            self._secrets.append(s)

    def add_secrets(self, secrets: Iterable[str]) -> None:
        for secret in secrets:
            self.add_secret(secret)

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)
        record.msg = redact_text(rendered, self._secrets)
        record.args = None

        if record.exc_info:
            exc_type, exc_val, exc_tb = record.exc_info
            formatted = "".join(traceback.format_exception(exc_type, exc_val, exc_tb)).rstrip()
            record.exc_text = redact_text(formatted, self._secrets)
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = redact_text(str(record.exc_text), self._secrets)
        return True


def configure_logging(
    log_dir: Path,
    filename_prefix: str,
    tz: ZoneInfo,
    secrets: Iterable[str] = (),
    force: bool = True,
) -> tuple[Path, SecretRedactingFilter]:
    """Configure UTF-8 file + stdout logging with automatic secret redaction."""
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / f"{filename_prefix}_{datetime.now(tz):%Y-%m-%d_%H-%M-%S}.log"

    redactor = SecretRedactingFilter(secrets)
    handlers: list[logging.Handler] = [
        logging.FileHandler(log_file, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ]
    for handler in handlers:
        handler.addFilter(redactor)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
        handlers=handlers,
        force=force,
    )
    root_logger = logging.getLogger()
    root_logger.addFilter(redactor)
    return log_file, redactor


def log_exception_redacted(
    logger: logging.Logger,
    message: str,
    exc: BaseException,
    secrets: Iterable[str] = (),
) -> None:
    """Log an exception and full chained traceback after scrubbing all sensitive values."""
    tb_text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)).rstrip()
    clean_msg = redact_text(message, secrets)
    clean_tb = redact_text(tb_text, secrets)
    if clean_tb:
        logger.error("%s\n%s", clean_msg, clean_tb)
    else:
        logger.error("%s", clean_msg)
