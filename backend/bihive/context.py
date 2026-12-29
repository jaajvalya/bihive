"""Request context (correlation ID, caller address) and structured JSON logging with redaction."""

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import UTC, datetime

correlation_id: ContextVar[str] = ContextVar("correlation_id", default="")
client_ip: ContextVar[str] = ContextVar("client_ip", default="")

_SECRET_KEYS = re.compile(r"(secret|password|token|authorization|cookie|api[_-]?key|connection_string)", re.I)
_SECRET_TEXT = [
    (re.compile(r"(mongodb(?:\+srv)?://)[^@\s/]+@", re.I), r"\1[removed]@"),
    (re.compile(r"\b(Bearer)\s+[A-Za-z0-9._~+/=-]+", re.I), r"\1 [removed]"),
    (re.compile(r"\b(dapi|dose)[a-f0-9]{32,}\b", re.I), "[removed]"),
    (re.compile(r"((?:secret|password|token|api[_-]?key)\s*[=:]\s*)[^\s,;&]+", re.I), r"\1[removed]"),
]


def redact(value):
    if isinstance(value, dict):
        return {k: "[removed]" if _SECRET_KEYS.search(str(k)) else redact(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact(v) for v in value]
    if isinstance(value, str):
        for pattern, replacement in _SECRET_TEXT:
            value = pattern.sub(replacement, value)
    return value


class JsonFormatter(logging.Formatter):
    def format(self, record):
        entry = {
            "at": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": redact(record.getMessage()),
            "correlation_id": correlation_id.get(),
        }
        if isinstance(getattr(record, "fields", None), dict):
            entry.update(redact(record.fields))
        if record.exc_info:
            entry["exception"] = redact(self.formatException(record.exc_info))
        return json.dumps(entry, default=str)


def configure_logging() -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    for noisy in ("azure", "httpx", "pymongo", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
