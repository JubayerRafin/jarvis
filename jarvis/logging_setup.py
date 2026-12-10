"""Structured JSON logs with secret redaction.

Every record is one JSON line. Extra fields such as task_id, agent, model
and cost_usd are included, so logs can be filtered per task or per agent.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Iterable

from .timeutil import iso, utcnow

_SECRET_ENV_HINTS = ("KEY", "TOKEN", "SECRET", "PASSWORD")
_SECRET_PATTERNS = (
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}"),          # Anthropic keys
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_\-]{30,}\b"),    # Telegram bot tokens
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),  # GitHub tokens
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),     # GitHub fine-grained tokens
)
_STANDARD_ATTRS = set(vars(logging.makeLogRecord({}))) | {"message", "asctime"}
REDACTED = "[REDACTED]"


class Redactor:
    """Masks known secret values and secret-shaped strings."""

    def __init__(self, extra_values: Iterable[str] = ()) -> None:
        values = {
            v for k, v in os.environ.items()
            if v and len(v) >= 8 and any(h in k.upper() for h in _SECRET_ENV_HINTS)
        }
        values.update(v for v in extra_values if v and len(v) >= 8)
        # Longest first so a value containing another is fully masked.
        self._values = sorted(values, key=len, reverse=True)

    def __call__(self, text: str) -> str:
        for value in self._values:
            text = text.replace(value, REDACTED)
        for pattern in _SECRET_PATTERNS:
            text = pattern.sub(REDACTED, text)
        return text


class JsonFormatter(logging.Formatter):
    def __init__(self, redactor: Redactor) -> None:
        super().__init__()
        self.redactor = redactor

    def format(self, record: logging.LogRecord) -> str:
        data = {
            "ts": iso(utcnow()),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key not in _STANDARD_ATTRS and not key.startswith("_"):
                data[key] = value
        if record.exc_info:
            data["exc"] = self.formatException(record.exc_info)
        return self.redactor(json.dumps(data, default=str, ensure_ascii=False))


def setup_logging(level: str = "INFO", log_dir: Path | None = None,
                  redactor: Redactor | None = None) -> Redactor:
    redactor = redactor or Redactor()
    formatter = JsonFormatter(redactor)
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(level.upper())

    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(formatter)
    root.addHandler(stream)

    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            log_dir / "jarvis.jsonl", maxBytes=5_000_000, backupCount=5, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)

    # HTTP client loggers print request URLs, and Telegram URLs contain the
    # bot token. Keep them quiet; the redactor is a second line of defence.
    for noisy in ("httpx", "httpx2", "httpcore", "telegram", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return redactor
