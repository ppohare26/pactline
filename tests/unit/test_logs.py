"""Structured JSON logs with run correlation (NFR-06, T-NFR-006)."""

from __future__ import annotations

import io
import json
import logging

from pactline import logs


def test_json_lines_carry_the_run_context() -> None:
    stream = io.StringIO()
    logs.configure("INFO", stream)
    log = logging.getLogger("pactline.test")
    with logs.log_context(run_id="r1", partition="GW-20260101T00"):
        log.info("loaded", extra={"rows": 3})
        with logs.log_context(partition="GW-20260101T01"):
            log.warning("nested")
    log.info("outside")
    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert lines[0]["run_id"] == "r1" and lines[0]["rows"] == 3 and lines[0]["level"] == "INFO"
    assert lines[1]["partition"] == "GW-20260101T01" and lines[1]["run_id"] == "r1"
    assert "run_id" not in lines[2]  # context does not leak after the block
    assert logs.current_context() == {}


def test_context_is_kept_when_formatted_later() -> None:
    log = logging.getLogger("pactline.test.late")
    with logs.log_context(run_id="r2"):
        record = log.makeRecord(log.name, logging.INFO, __file__, 1, "msg", (), None)
    doc = json.loads(logs.JsonFormatter().format(record))  # formatted after the block ended
    assert doc["run_id"] == "r2"


def test_exceptions_are_included_and_other_loggers_untouched() -> None:
    stream = io.StringIO()
    logs.configure("INFO", stream)
    try:
        raise ValueError("boom")
    except ValueError:
        logging.getLogger("pactline.test").exception("failed")
    doc = json.loads(stream.getvalue().splitlines()[-1])
    assert "ValueError: boom" in doc["exc"]
    with logs.log_context(run_id="r3"):
        other = logging.getLogger("thirdparty").makeRecord("thirdparty", logging.INFO, "f", 1, "m", (), None)
    assert not hasattr(other, "run_id")
    assert logging.makeLogRecord({}).name is None  # library-created records still work


def test_configure_is_idempotent() -> None:
    logs.configure("INFO", io.StringIO())
    logs.configure("DEBUG", io.StringIO())
    handlers = [h for h in logging.getLogger("pactline").handlers if getattr(h, "_pactline_json", False)]
    assert len(handlers) == 1
