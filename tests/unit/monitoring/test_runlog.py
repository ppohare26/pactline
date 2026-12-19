"""Run records in `ops` and incident candidates (Stage 5, decisions A and B)."""

from __future__ import annotations

import json
import logging

import duckdb
import pytest

from pactline.contracts.models import Severity
from pactline.engine.datasets import DatasetResult
from pactline.engine.runner import RuleResult, RunCounts, RunResult
from pactline.engine.schema import SchemaFinding
from pactline.monitoring import runlog
from pactline.monitoring.sla import SlaResult


def _result(**kw: object) -> RunResult:
    base: dict[str, object] = {
        "run_id": "r1",
        "contract_id": "c",
        "contract_version": "1.0.0",
        "object_name": "t",
        "batch_id": "B-01",
        "status": "succeeded",
        "counts": RunCounts(10, 7, 2, 1, 3),
    }
    return RunResult(**(base | kw))  # type: ignore[arg-type]


RULES = [
    RuleResult("t.v:range", "v", "range", Severity.ERROR, 2),
    RuleResult("t.v:spike", "spike", "custom", Severity.WARNING, 3),
    RuleResult("t.k:fk", "k", "fk", Severity.ERROR, 0),
    RuleResult("t.z:skipped", "z", "custom", Severity.ERROR, 0, "not evaluated: no rows"),
]
DATASETS = [DatasetResult("vol", "rowCount", Severity.ERROR, False, 10.0, [20, 250], "too few")]
SLAS = [
    SlaResult("fresh", "latency", "t.ts", False, 3.5, 2, "h", "stale"),
    SlaResult("vol", "rowCount", None, False, 10.0, [20, 250], "rows"),
    SlaResult("freq", "frequency", None, None, None, 1, "h"),
]


def test_record_writes_the_run_and_every_check(con: duckdb.DuckDBPyConnection) -> None:
    res = _result(rule_results=RULES, dataset_results=DATASETS,
                  schema_findings=[SchemaFinding("t.x:schema.drift_extra", "drift_extra", "x", False, "new")])  # fmt: skip
    runlog.record(con, res, "load", SLAS)
    run = con.execute(
        "SELECT kind, status, rows_in, rows_valid, rows_quarantined, reconciled FROM ops.run_log"
    )
    assert run.fetchall() == [("load", "succeeded", 10, 7, 2, True)]
    rows = con.execute(
        "SELECT check_kind, check_id, severity, passed, failed_rows, threshold FROM ops.check_result ORDER BY ALL"
    ).fetchall()
    assert ("schema", "t.x:schema.drift_extra", "warning", True, None, None) in rows
    assert ("rule", "t.v:range", "error", False, 2, None) in rows
    assert ("rule", "t.v:spike", "warning", False, 3, None) in rows
    assert ("rule", "t.k:fk", "error", True, 0, None) in rows
    assert ("rule", "t.z:skipped", "error", None, 0, None) in rows  # not evaluated is not a pass
    assert ("dataset", "vol", "error", False, None, json.dumps([20, 250])) in rows
    assert ("sla", "fresh", "error", False, None, "2") in rows
    assert ("sla", "freq", "error", None, None, "1") in rows
    assert len(rows) == 1 + len(RULES) + len(DATASETS) + len(SLAS)


def test_record_is_one_transaction(con: duckdb.DuckDBPyConnection, monkeypatch: pytest.MonkeyPatch) -> None:
    runlog.ensure_ops(con)
    con.execute("DROP TABLE ops.check_result")
    con.execute("CREATE TABLE ops.check_result (only_one_column VARCHAR)")  # inserting checks fails
    with pytest.raises(duckdb.Error):
        runlog.record(con, _result(rule_results=RULES), "load")
    assert con.execute("SELECT count(*) FROM ops.run_log").fetchone() == (0,)


def test_incident_candidates_for_a_clean_run_are_empty() -> None:
    clean = _result(counts=RunCounts(5, 5, 0, 0, 0), rule_results=[RULES[2]])
    assert runlog.incident_candidates(clean, [SLAS[2]]) == []


def test_incident_candidates_by_severity() -> None:
    res = _result(rule_results=RULES, dataset_results=DATASETS)
    got = {(c.rule, c.severity) for c in runlog.incident_candidates(res, SLAS)}
    # error rows quarantined, failed error dataset rule and a stale feed are high; warnings,
    # passing rules, unevaluated SLAs and the volume SLA (already the dataset rule) are not raised.
    assert got == {("t.v:range", "high"), ("vol", "high"), ("fresh", "high")}


def test_a_blocked_batch_is_critical_per_blocking_finding() -> None:
    findings = [
        SchemaFinding("t.v:schema.missing_required", "missing_required", "v", True, "column 'v' is missing"),
        SchemaFinding("t.x:schema.drift_extra", "drift_extra", "x", False, "new column"),
    ]
    res = _result(status="blocked", counts=RunCounts(4), schema_findings=findings)
    [c] = runlog.incident_candidates(res)
    assert (c.rule, c.severity, c.asset, c.batch_id) == (
        "t.v:schema.missing_required",
        "critical",
        "silver/t",
        "B-01",
    )


def test_a_reconciliation_mismatch_is_critical() -> None:
    res = _result(counts=RunCounts(10, 7, 1, 0, 0))
    assert [(c.rule, c.severity) for c in runlog.incident_candidates(res)] == [("reconciliation", "critical")]


def test_fingerprint_is_stable_per_asset_and_rule() -> None:
    a = runlog.IncidentCandidate("silver/t", "t.v:range", "high", "B-01", "r1", "x")
    b = runlog.IncidentCandidate("silver/t", "t.v:range", "high", "B-07", "r9", "other")
    c = runlog.IncidentCandidate("gold/t", "t.v:range", "high", "B-01", "r1", "x")
    assert a.fingerprint == b.fingerprint != c.fingerprint and len(a.fingerprint) == 16


def test_asset_can_be_named(caplog: pytest.LogCaptureFixture) -> None:
    res = _result(rule_results=RULES)
    [c] = runlog.incident_candidates(res, asset="gold/t")
    assert c.asset == "gold/t"
    with caplog.at_level(logging.WARNING, logger="pactline.monitoring.runlog"):
        runlog.emit([c])
    [rec] = caplog.records
    assert rec.event == "incident_candidate" and rec.fingerprint == c.fingerprint  # type: ignore[attr-defined]
