"""Structured JSON logs with run correlation (NFR-06).

Every record from a `pactline.*` logger is one JSON object per line with `ts`, `level`, `logger`,
`msg`, the current `run_id` (and `partition`, when set) plus any `extra={...}` fields. Context is
held in context variables, so it follows the code that set it and never leaks between runs, and it
is stamped onto each record when the record is created, so a handler that formats the record later
(or elsewhere) still sees the run it came from.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

_context: contextvars.ContextVar[tuple[tuple[str, str], ...]] = contextvars.ContextVar(
    "pactline_log_context", default=()
)
_RESERVED = set(vars(logging.makeLogRecord({}))) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        doc: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, value in vars(record).items():
            if key not in _RESERVED and not key.startswith("_"):
                doc[key] = value
        if record.exc_info:
            doc["exc"] = self.formatException(record.exc_info)
        return json.dumps(doc, default=str, sort_keys=True)


@contextlib.contextmanager
def log_context(**fields: str) -> Iterator[None]:
    token = _context.set(tuple({**dict(_context.get()), **fields}.items()))
    try:
        yield
    finally:
        _context.reset(token)


_base_factory = logging.getLogRecordFactory()


def _record_factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
    record = _base_factory(*args, **kwargs)
    if isinstance(record.name, str) and record.name.startswith("pactline"):
        for key, value in _context.get():
            if not hasattr(record, key):
                setattr(record, key, value)
    return record


if getattr(logging.getLogRecordFactory(), "__name__", "") != "_record_factory":
    logging.setLogRecordFactory(_record_factory)


def current_context() -> dict[str, str]:
    return dict(_context.get())


def configure(level: str = "INFO", stream: Any = None) -> None:
    """Attach the JSON handler to the `pactline` logger (idempotent)."""
    logger = logging.getLogger("pactline")
    logger.setLevel(level)
    for h in list(logger.handlers):
        if getattr(h, "_pactline_json", False):
            logger.removeHandler(h)
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonFormatter())
    handler._pactline_json = True  # type: ignore[attr-defined]
    logger.addHandler(handler)
    logger.propagate = True
