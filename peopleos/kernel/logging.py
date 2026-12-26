"""Structured, redacted logging.

Every log record passes through the PII masker so an identifier can never land in a log file.
Use `get_logger(__name__)` everywhere; never `print` personal data.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime

from peopleos.kernel.pii.patterns import mask_text


class RedactingJsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        message = record.getMessage()
        message, _ = mask_text(message)
        payload: dict[str, object] = {
            "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": message,
        }
        for key in ("run_id", "step_id", "principal", "event"):
            val = getattr(record, key, None)
            if val is not None:
                payload[key] = mask_text(str(val))[0]
        if record.exc_info:
            payload["exc"] = mask_text(self.formatException(record.exc_info))[0]
        return json.dumps(payload, ensure_ascii=False)


_configured = False


def configure_logging(level: str = "INFO") -> None:
    global _configured
    if _configured:
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(RedactingJsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    for noisy in ("httpx", "httpx2", "httpcore", "uvicorn.access", "psycopg.pool"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    _configured = True


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
