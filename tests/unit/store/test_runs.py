"""Run records and incidents in the metadata store (FR-10, FR-17; T-ENG-035, T-MON-006, T-MON-007)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from pactline.config import Settings
from pactline.contracts.models import Severity
from pactline.engine.datasets import DatasetResult
from pactline.engine.runner import RuleResult, RunCounts, RunResult
from pactline.engine.schema import SchemaFinding
from pactline.monitoring.sla import SlaResult
from pactline.store import incidents, models
from pactline.store.db import ready_engine, session
from pactline.store.incidents import IncidentError
from pactline.store.models import (
    CheckResult,
    Incident,
    IncidentEvent,
    MetricObservation,
    PipelineRun,
    QuarantineBatch,
)
from pactline.store.runs import mark_discarded, record_run

RULES = [
    RuleResult("t.v:range", "v", "range", Severity.ERROR, 2),
    RuleResult("t.v:spike", "spike", "custom", Severity.WARNING, 3),
    RuleResult("t.k:fk", "k", "fk", Severity.ERROR, 0),
    RuleResult("t.z:skipped", "z", "custom", Severity.ERROR, 0, "not evaluated: no rows"),
]
DATASETS = [DatasetResult("vol", "rowCount", Severity.ERROR, False, 10.0, [20, 250], "too few")]
SLAS = [
    SlaResult("fresh", "latency", "t.ts", False, 3.5, 2, "h", "stale"),
    SlaResult("freq", "frequency", None, None, None, 1, "h"),
]


def _result(**kw: object) -> RunResult:
    base: dict[str, object] = {
        "run_id": "r1", "contract_id": "c", "contract_version": "1.0.0", "object_name": "t",
        "batch_id": "B-01", "status": "succeeded", "counts": RunCounts(10, 7, 2, 1, 3),
    }  # fmt: skip
    return RunResult(**(base | kw))  # type: ignore[arg-type]


def _events(incident_id: int) -> list[str]:
    with session() as s:
        return list(
            s.scalars(
                select(IncidentEvent.event_type)
                .where(IncidentEvent.incident_id == incident_id)
                .order_by(IncidentEvent.id)
            )
        )


def test_record_writes_the_run_every_check_metrics_and_the_batch() -> None:
    res = _result(rule_results=RULES, dataset_results=DATASETS,
                  schema_findings=[SchemaFinding("t.x:schema.drift_extra", "drift_extra", "x", False, "new")])  # fmt: skip
    rec = record_run(Settings(), res, "load", SLAS)
    assert rec.status == "succeeded"
    with session() as s:
        run = s.get(PipelineRun, rec.id)
        assert run is not None
        assert (run.kind, run.asset_key, run.partition_key, run.rows_in, run.rows_valid) == (
            "load", "silver/t", "B-01", 10, 7,
        )  # fmt: skip
        rows = [
            (c.check_kind, c.check_key, c.severity, c.passed, c.failed_rows, c.threshold)
            for c in s.scalars(select(CheckResult).where(CheckResult.run_id == rec.id))
        ]
        metrics = dict(s.execute(select(MetricObservation.metric, MetricObservation.value)).all())
        [batch] = s.scalars(select(QuarantineBatch)).all()
    assert ("schema", "t.x:schema.drift_extra", "warning", True, None, None) in rows
    assert ("rule", "t.v:range", "error", False, 2, None) in rows
    assert ("rule", "t.k:fk", "error", True, 0, None) in rows
    assert ("rule", "t.z:skipped", "error", None, 0, None) in rows  # not evaluated is not a pass
    assert ("dataset", "vol", "error", False, None, [20, 250]) in rows
    assert ("sla", "fresh", "error", False, None, 2) in rows
    assert ("reconciliation", "reconciliation", "error", True, None,
            "rows_in = rows_valid + rows_quarantined + rows_deduplicated") in rows  # fmt: skip
    assert len(rows) == 1 + len(RULES) + len(DATASETS) + len(SLAS) + 1
    assert metrics["rows_in"] == 10 and metrics["quarantine_rate"] == 0.2 and metrics["dataset:vol"] == 10
    assert (batch.table_ref, batch.batch_id, batch.row_count, batch.status) == ("t", "B-01", 2, "open")


def test_record_is_one_transaction(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("store down mid-write")

    monkeypatch.setattr(incidents, "raise_incidents", boom)
    with pytest.raises(RuntimeError):
        record_run(Settings(), _result(rule_results=RULES), "load")
    with ready_engine().connect() as con:
        assert con.execute(text("SELECT count(*) FROM pipeline_run")).scalar() == 0
        assert con.execute(text("SELECT count(*) FROM check_result")).scalar() == 0


def test_a_reconciliation_mismatch_is_a_failed_run_and_a_critical_incident() -> None:  # T-ENG-035
    bad = _result(counts=RunCounts(10, 7, 2, 0, 0))  # one row unaccounted for
    rec = record_run(Settings(), bad, "load")
    assert rec.status == "failed" and len(rec.opened) == 1
    with session() as s:
        incident = s.get(Incident, rec.opened[0])
        assert incident is not None
        assert (incident.rule_key, incident.severity, incident.status) == (
            "reconciliation",
            "critical",
            "open",
        )
        check = s.scalar(select(CheckResult).where(CheckResult.check_kind == "reconciliation"))
        assert check is not None and check.passed is False
    assert _events(rec.opened[0]) == ["opened"]


def test_the_database_refuses_an_unreconciled_succeeded_run() -> None:
    now = datetime.now(UTC)
    with pytest.raises(IntegrityError, match="reconciled"), session() as s:
        s.add(PipelineRun(orchestrator_run_id="r", kind="load", asset_key="silver/t", object_name="t",
                          partition_key="B", status="succeeded", started_at=now, ended_at=now, rows_in=3,
                          rows_valid=1, rows_quarantined=1, rows_deduplicated=0, rows_warned=0, duration_s=0,
                          code_version="x", contract_odcs_id="c", contract_version="1"))  # fmt: skip


def test_a_repeated_failure_updates_one_open_incident() -> None:  # T-MON-006
    first = record_run(Settings(), _result(rule_results=RULES[:1]), "load")
    second = record_run(Settings(), _result(rule_results=RULES[:1], batch_id="B-02", run_id="r2"), "load")
    assert first.opened == second.opened
    with session() as s:
        [incident] = s.scalars(select(Incident)).all()
        assert incident.occurrences == 2 and incident.severity == "high"
    assert _events(incident.id) == ["opened", "recurred"]


def test_one_open_incident_per_fingerprint_is_enforced_by_the_database() -> None:
    now = datetime.now(UTC)

    def add(status: str = "open") -> None:
        with session() as s:
            s.add(Incident(fingerprint="f" * 16, asset_key="a", rule_key="r", title="t", severity="high",
                           status=status, opened_at=now, last_seen_at=now, occurrences=1,
                           resolved_at=now if status == "resolved" else None))  # fmt: skip

    add("resolved")
    add()  # a resolved incident does not block a new one
    with pytest.raises(IntegrityError):
        add()


def test_a_passing_run_adds_passed_again_without_resolving() -> None:
    rec = record_run(Settings(), _result(rule_results=RULES[:1]), "load")
    clean = RuleResult("t.v:range", "v", "range", Severity.ERROR, 0)
    again = record_run(Settings(), _result(rule_results=[clean], counts=RunCounts(5, 5, 0, 0, 0)), "load")
    assert again.passed_again == rec.opened
    with session() as s:
        incident = s.get(Incident, rec.opened[0])
        assert incident is not None and incident.status == "open"
    assert _events(rec.opened[0]) == ["opened", "passed_again"]


def test_auto_resolve_only_when_no_quarantined_row_still_fails() -> None:  # FR-17, decision B
    rec = record_run(Settings(), _result(rule_results=RULES[:1]), "load")
    with session() as s:
        assert incidents.auto_resolve(s, "silver/t", ["t.v:range"], lambda _r: 3, None) == []
    with session() as s:
        [done] = incidents.auto_resolve(s, "silver/t", ["t.v:range"], lambda _r: 0, None)
        assert done.status == "resolved" and done.resolved_at is not None
    assert _events(rec.opened[0]) == ["opened", "auto_resolved"]


def test_transitions_follow_the_lifecycle() -> None:  # T-MON-007
    a = record_run(Settings(), _result(rule_results=RULES[:1]), "load").opened[0]
    b = record_run(Settings(), _result(dataset_results=DATASETS), "load").opened[0]
    with session() as s:
        assert incidents.change(s, a, "acknowledged", actor="api").status == "acknowledged"
    with session() as s:
        done = incidents.change(s, a, "resolved", root_cause="sensor recalibrated", actor="api")
        assert done.root_cause == "sensor recalibrated"
    with session() as s:
        assert incidents.change(s, b, "resolved").status == "resolved"  # open -> resolved
    for target in ("open", "acknowledged", "resolved"):
        with pytest.raises(IncidentError) as err, session() as s:
            incidents.change(s, a, target)
        assert err.value.code == "invalid_transition"
    with pytest.raises(IncidentError) as missing, session() as s:
        incidents.change(s, 999, "resolved")
    assert missing.value.code == "not_found"
    assert _events(a) == ["opened", "acknowledged", "resolved"]


def test_a_root_cause_alone_is_a_note() -> None:
    a = record_run(Settings(), _result(rule_results=RULES[:1]), "load").opened[0]
    with session() as s:
        assert incidents.change(s, a, root_cause="upstream unit change").root_cause == "upstream unit change"
    assert _events(a) == ["opened", "note"]


def test_replay_and_reload_update_the_quarantined_batch() -> None:
    record_run(Settings(), _result(), "load")
    record_run(Settings(), _result(counts=RunCounts(2, 2, 0, 0, 0)), "replay")
    with session() as s:
        [batch] = s.scalars(select(QuarantineBatch)).all()
        assert (batch.status, batch.row_count, batch.replay_run_id is not None) == ("replayed", 0, True)
    record_run(Settings(), _result(), "load")
    with session() as s:
        mark_discarded(s, "t", "B-01")
    with session() as s:
        [batch] = s.scalars(select(QuarantineBatch)).all()
        assert (batch.status, batch.row_count) == ("discarded", 0)


def test_blocked_and_missing_batches_have_no_reconciliation_check_or_batch() -> None:
    finding = SchemaFinding("t.x:schema.type_mismatch", "type_mismatch", "x", True, "VARCHAR")
    rec = record_run(
        Settings(), _result(status="blocked", counts=RunCounts(), schema_findings=[finding]), "load"
    )
    with session() as s:
        kinds = set(s.scalars(select(CheckResult.check_kind).where(CheckResult.run_id == rec.id)))
        assert kinds == {"schema"} and s.scalars(select(QuarantineBatch)).all() == []
        incident = s.get(Incident, rec.opened[0])
        assert incident is not None and incident.severity == "critical"


def test_the_active_contract_version_is_immutable() -> None:
    now = datetime.now(UTC)
    with ready_engine().begin() as con:
        con.execute(text("INSERT INTO contract (odcs_id, version, status, yaml, checksum, created_at) "
                         "VALUES ('c', '1.0.0', 'active', 'a', :h, :t)"), {"h": "0" * 64, "t": now.isoformat()})  # fmt: skip
    with pytest.raises(IntegrityError, match="immutable"), ready_engine().begin() as con:
        con.execute(text("UPDATE contract SET yaml = 'b'"))
    with pytest.raises(IntegrityError, match="immutable"), ready_engine().begin() as con:
        con.execute(text("DELETE FROM contract"))
    with ready_engine().begin() as con:  # its status may still change
        con.execute(text("UPDATE contract SET status = 'deprecated'"))


@pytest.mark.parametrize(
    ("model", "column", "values"),
    [
        (PipelineRun, "kind", models.RUN_KINDS),
        (PipelineRun, "status", models.RUN_STATUSES),
        (CheckResult, "check_kind", models.CHECK_KINDS),
        (CheckResult, "severity", models.SEVERITIES),
        (Incident, "severity", models.INCIDENT_SEVERITIES),
        (Incident, "status", models.INCIDENT_STATUSES),
        (IncidentEvent, "event_type", models.INCIDENT_EVENTS),
        (QuarantineBatch, "status", models.BATCH_STATUSES),
        (models.Contract, "status", models.CONTRACT_STATUSES),
        (models.Alert, "status", models.ALERT_STATUSES),
        (models.Alert, "channel", models.ALERT_CHANNELS),
    ],
)
def test_every_allowed_value_fits_its_column(model: type, column: str, values: tuple[str, ...]) -> None:
    """SQLite ignores VARCHAR lengths; PostgreSQL does not (found on PostgreSQL in Stage 6 QA)."""
    length = model.__table__.c[column].type.length
    assert max(len(v) for v in values) <= length


def test_the_migration_matches_the_models() -> None:
    """Autogenerate finds nothing to change: the shipped migration builds exactly the models."""
    from alembic.autogenerate import compare_metadata
    from alembic.runtime.migration import MigrationContext

    from pactline.store.models import Base

    with ready_engine().connect() as con:
        diff = compare_metadata(MigrationContext.configure(con, opts={"compare_type": True}), Base.metadata)
    assert diff == []


def test_downgrade_and_upgrade_round_trip(tmp_path: Path) -> None:
    from alembic import command
    from sqlalchemy import inspect, make_url

    from pactline.store import db

    url = make_url(f"sqlite:///{tmp_path / 'round.sqlite'}")
    db.upgrade(url)
    cfg = db.alembic_config(url)
    with db.engine_for(url).begin() as con:
        cfg.attributes["connection"] = con
        command.downgrade(cfg, "base")
    assert set(inspect(db.engine_for(url)).get_table_names()) <= {"alembic_version"}
    db.upgrade(url)
    assert "incident" in inspect(db.engine_for(url)).get_table_names()


def test_alert_rows_survive_a_downgrade_to_0001_and_back(tmp_path: Path) -> None:
    """D-031: 0001 has no `logged` status, so the downgrade must map it, not fail on the check."""
    from alembic import command
    from sqlalchemy import make_url

    from pactline.store import db

    url = make_url(f"sqlite:///{tmp_path / 'alerts.sqlite'}")
    db.upgrade(url)
    rows = [("log", "logged"), ("slack", "sent"), ("slack", "failed"), ("discord", "suppressed")]
    with db.engine_for(url).begin() as con:
        con.execute(
            text(
                "INSERT INTO incident (id, fingerprint, asset_key, rule_key, title, severity, status,"
                " opened_at, last_seen_at, occurrences) VALUES (1, 'f', 'silver/x', 'r', 't', 'high',"
                " 'open', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 1)"
            )
        )
        for channel, status in rows:
            con.execute(
                text(
                    "INSERT INTO alert (incident_id, channel, status, created_at)"
                    " VALUES (1, :c, :s, CURRENT_TIMESTAMP)"
                ),
                {"c": channel, "s": status},
            )
    cfg = db.alembic_config(url)
    with db.engine_for(url).begin() as con:
        cfg.attributes["connection"] = con
        command.downgrade(cfg, "0001")
    with db.engine_for(url).connect() as con:
        assert con.execute(text("SELECT count(*) FROM alert WHERE status = 'sent'")).scalar() == 2
    db.upgrade(url)
    with db.engine_for(url).connect() as con:
        back = con.execute(text("SELECT channel, status FROM alert ORDER BY id")).all()
    assert [tuple(r) for r in back] == rows


def test_anomaly_checks_survive_a_downgrade_to_0002_and_back(tmp_path: Path) -> None:
    """0002 has no `anomaly` check kind: the downgrade keeps the rows as dataset checks."""
    from alembic import command
    from sqlalchemy import make_url

    from pactline.store import db

    url = make_url(f"sqlite:///{tmp_path / 'anomaly.sqlite'}")
    db.upgrade(url)
    with db.engine_for(url).begin() as con:
        con.execute(
            text(
                "INSERT INTO pipeline_run (id, orchestrator_run_id, kind, asset_key, object_name, partition_key,"
                " status, started_at, ended_at, rows_in, rows_valid, rows_quarantined, rows_deduplicated,"
                " rows_warned, duration_s, code_version, contract_odcs_id, contract_version) VALUES (1, 'r',"
                " 'load', 'silver/t', 't', 'B', 'succeeded', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 1, 1, 0, 0, 0,"
                " 0, 'x', 'c', '1.0.0')"
            )
        )
        for kind, key in [("anomaly", "anomaly:rows_distinct"), ("dataset", "vol"), ("rule", "t.v:range")]:
            con.execute(
                text(
                    "INSERT INTO check_result (run_id, check_kind, check_key, severity, observed, threshold, evaluated_at)"
                    " VALUES (1, :k, :key, 'warning', 'null', 'null', CURRENT_TIMESTAMP)"
                ),
                {"k": kind, "key": key},
            )
    cfg = db.alembic_config(url)
    with db.engine_for(url).begin() as con:
        cfg.attributes["connection"] = con
        command.downgrade(cfg, "0002")
    with db.engine_for(url).connect() as con:
        assert (
            con.execute(text("SELECT count(*) FROM check_result WHERE check_kind = 'dataset'")).scalar() == 2
        )
        with pytest.raises(IntegrityError):
            con.execute(
                text(
                    "INSERT INTO check_result (run_id, check_kind, check_key, severity, observed, threshold, evaluated_at)"
                    " VALUES (1, 'anomaly', 'x', 'warning', 'null', 'null', CURRENT_TIMESTAMP)"
                )
            )
    db.upgrade(url)
    with db.engine_for(url).connect() as con:
        back = con.execute(text("SELECT check_kind, check_key FROM check_result ORDER BY id")).all()
    assert [tuple(r) for r in back] == [
        ("anomaly", "anomaly:rows_distinct"), ("dataset", "vol"), ("rule", "t.v:range"),
    ]  # fmt: skip
