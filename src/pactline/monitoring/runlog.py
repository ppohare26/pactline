"""Run records and incident candidates (Stage 5; the metadata store takes over in Stage 6).

Every engine run (pipeline load, replay, `pactline check`) is written to two tables in the
warehouse's `ops` schema:

* `ops.run_log`: one row per run and batch, with the reconciliation counts (`kind`: `load`,
  `replay`, `gold_check`, `check`);
* `ops.check_result`: one row per schema finding, row rule, dataset rule and SLA.

A failure that should open an incident (FR-17, Stage 6) is logged now as an `incident_candidate`
event with a stable fingerprint per (asset, rule), so Stage 6 can open and deduplicate incidents
from the same signal.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import duckdb

from pactline.contracts.models import Severity
from pactline.engine.runner import RunResult
from pactline.monitoring.sla import SlaResult

log = logging.getLogger(__name__)

RUN_LOG = """CREATE TABLE IF NOT EXISTS ops.run_log (
    run_id VARCHAR, kind VARCHAR, object VARCHAR, batch_id VARCHAR, contract_id VARCHAR,
    contract_version VARCHAR, status VARCHAR, rows_in BIGINT, rows_valid BIGINT, rows_quarantined BIGINT,
    rows_deduplicated BIGINT, rows_warned BIGINT, reconciled BOOLEAN, duration_s DOUBLE,
    recorded_at TIMESTAMP)"""
CHECK_RESULT = """CREATE TABLE IF NOT EXISTS ops.check_result (
    run_id VARCHAR, object VARCHAR, batch_id VARCHAR, check_kind VARCHAR, check_id VARCHAR,
    severity VARCHAR, passed BOOLEAN, failed_rows BIGINT, observed DOUBLE, threshold VARCHAR,
    detail VARCHAR, recorded_at TIMESTAMP)"""


@dataclass(frozen=True)
class IncidentCandidate:
    asset: str
    rule: str
    severity: str  # critical | high
    batch_id: str
    run_id: str
    detail: str

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(f"{self.asset}|{self.rule}".encode()).hexdigest()[:16]


def ensure_ops(con: duckdb.DuckDBPyConnection) -> None:
    con.execute("CREATE SCHEMA IF NOT EXISTS ops")
    con.execute(RUN_LOG)
    con.execute(CHECK_RESULT)


def _threshold(value: Any) -> str | None:
    return None if value is None else json.dumps(value, default=str)


def record(
    con: duckdb.DuckDBPyConnection, result: RunResult, kind: str, sla: Sequence[SlaResult] = ()
) -> None:
    """Write one run and all its check results (one transaction)."""
    ensure_ops(con)
    now = datetime.now(UTC).replace(tzinfo=None)
    c = result.counts
    checks: list[tuple[Any, ...]] = []

    def check(
        kind_: str,
        check_id: str,
        severity: str,
        passed: bool | None,
        failed: int | None = None,
        observed: float | None = None,
        threshold: Any = None,
        detail: str | None = None,
    ) -> None:
        checks.append((result.run_id, result.object_name, result.batch_id, kind_, check_id, severity, passed,
                       failed, observed, _threshold(threshold), detail, now))  # fmt: skip

    for f in result.schema_findings:
        check("schema", f.key, "error" if f.blocking else "warning", not f.blocking, detail=f.detail)
    for r in result.rule_results:
        check("rule", r.key, r.severity.value, None if r.note and not r.failed_rows else r.failed_rows == 0,
              r.failed_rows, detail=r.note)  # fmt: skip
    for d in result.dataset_results:
        check("dataset", d.id, d.severity.value, d.passed, None, d.observed, d.threshold, d.detail)
    for v in sla:
        check("sla", v.id, v.severity.value, v.passed, None, v.observed, v.threshold, v.detail)
    con.begin()
    try:
        con.execute(
            "INSERT INTO ops.run_log VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [result.run_id, kind, result.object_name, result.batch_id, result.contract_id, result.contract_version,
             result.status, c.rows_in, c.rows_valid, c.rows_quarantined, c.rows_deduplicated, c.rows_warned,
             c.reconciled, round(result.duration_s, 4), now],
        )  # fmt: skip
        if checks:
            con.executemany(
                "INSERT INTO ops.check_result VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", checks
            )
        con.commit()
    except BaseException:
        con.rollback()
        raise


def incident_candidates(
    result: RunResult, sla: Sequence[SlaResult] = (), asset: str | None = None
) -> list[IncidentCandidate]:
    """Failures that open or update an incident in Stage 6: a blocked batch or a reconciliation
    mismatch (critical); error-severity rows quarantined, error dataset checks and SLA breaches (high).
    `asset` defaults to the silver table the run wrote."""
    asset = asset or f"silver/{result.object_name}"
    out = []

    def add(rule: str, severity: str, detail: str) -> None:
        out.append(IncidentCandidate(asset, rule, severity, result.batch_id, result.run_id, detail))

    if result.status == "blocked":
        for s in result.schema_findings:
            if s.blocking:
                add(s.key, "critical", s.detail)
    if result.status != "blocked" and not result.counts.reconciled:
        add("reconciliation", "critical", "rows_in != valid + quarantined + deduplicated")
    for r in result.rule_results:
        if r.severity is Severity.ERROR and r.failed_rows:
            add(r.key, "high", f"{r.failed_rows} rows quarantined")
    for d in result.failed_dataset_errors:
        add(d.id, "high", f"observed {d.observed}, expected {d.threshold}")
    for v in sla:
        if v.breached and v.severity is Severity.ERROR and v.kind != "rowCount":  # volume = dataset rule
            add(
                v.id,
                "high",
                f"observed {v.observed} {v.unit or ''}, limit {v.threshold} {v.unit or ''}".strip(),
            )
    return out


def emit(candidates: Sequence[IncidentCandidate]) -> None:
    for c in candidates:
        log.warning(
            "incident candidate",
            extra={
                "event": "incident_candidate",
                "fingerprint": c.fingerprint,
                "asset": c.asset,
                "rule": c.rule,
                "severity": c.severity,
                "batch_id": c.batch_id,
                "detail": c.detail,
            },
        )
