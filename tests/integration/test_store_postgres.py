"""The metadata store on PostgreSQL 16 (ADR-0003, NFR-07; T-SEC-008).

Needs PostgreSQL from `make up` or the CI service container, with PACTLINE_PG_APP_PASSWORD and
PACTLINE_PG_READONLY_PASSWORD set (`make env` writes them). Every test uses its own ids, so the
suite can run against a database that already holds data.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import errors
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from typer.testing import CliRunner

from pactline.api.app import create_app
from pactline.cli import EXIT_OK, app
from pactline.config import Settings
from pactline.contracts.models import Severity
from pactline.contracts.registry import RegistryError
from pactline.engine.runner import RuleResult, RunCounts, RunResult
from pactline.store import db, incidents, lineage, registry
from pactline.store.db import Role, session
from pactline.store.models import Incident, IncidentEvent, PipelineRun
from pactline.store.runs import record_run
from tests.engine_helpers import contract_doc, make_contract, prop

pytestmark = pytest.mark.integration


@pytest.fixture
def pg(monkeypatch: pytest.MonkeyPatch) -> Iterator[Settings]:
    monkeypatch.delenv("PACTLINE_METADATA_URL", raising=False)  # the unit tests' SQLite store
    from pactline.config import get_settings

    get_settings.cache_clear()
    s = Settings()
    missing = [n for n, v in (("PG_PASSWORD", s.pg_password), ("PG_APP_PASSWORD", s.pg_app_password),
                              ("PG_READONLY_PASSWORD", s.pg_readonly_password)) if v is None]  # fmt: skip
    if missing:
        pytest.fail(f"set PACTLINE_{', PACTLINE_'.join(missing)} (run `make env` and `make up`)")
    r = CliRunner().invoke(app, ["db", "upgrade"])
    assert r.exit_code == EXIT_OK, r.output
    yield s
    get_settings.cache_clear()
    db.dispose_all()


def _connect(s: Settings, role: Role) -> psycopg.Connection:
    url = db.metadata_url(s, role)
    return psycopg.connect(host=url.host, port=url.port, dbname=url.database, user=url.username,
                           password=url.password, connect_timeout=5, autocommit=True)  # fmt: skip


def _run(tag: str, quarantined: int = 1, **kw: object) -> RunResult:
    base: dict[str, object] = {
        "run_id": tag, "contract_id": f"c-{tag}", "contract_version": "1.0.0", "object_name": f"t_{tag}",
        "batch_id": "B1", "status": "succeeded", "counts": RunCounts(4, 4 - quarantined, quarantined, 0, 0),
        "rule_results": [RuleResult(f"t_{tag}.v:range", "v", "range", Severity.ERROR, quarantined)],
    }  # fmt: skip
    return RunResult(**(base | kw))  # type: ignore[arg-type]


def test_the_store_is_at_head_and_the_app_connects_as_pactline_app(pg: Settings) -> None:
    engine = db.ready_engine(pg)
    assert engine.url.username == "pactline_app"
    assert db.current_revision(engine) == db.head_revision()
    with _connect(pg, Role.APP) as con:
        row = con.execute("SELECT current_user").fetchone()
    assert row == ("pactline_app",)


@pytest.mark.parametrize("table", ["contract", "pipeline_run", "check_result", "incident", "incident_event"])
def test_the_app_role_cannot_delete_history(pg: Settings, table: str) -> None:  # T-SEC-008
    with _connect(pg, Role.APP) as con, pytest.raises(errors.InsufficientPrivilege):
        con.execute(f"DELETE FROM {table} WHERE false")


def test_the_app_role_has_no_ddl(pg: Settings) -> None:  # T-SEC-008
    with _connect(pg, Role.APP) as con:
        with pytest.raises(errors.InsufficientPrivilege):
            con.execute("CREATE TABLE sneaky (id int)")
        with pytest.raises(errors.InsufficientPrivilege):
            con.execute("DROP TABLE pipeline_run")
        with pytest.raises(errors.InsufficientPrivilege):
            con.execute("ALTER TABLE incident ADD COLUMN x int")
        with pytest.raises(errors.InsufficientPrivilege):
            con.execute("TRUNCATE alert")
        with pytest.raises(errors.InsufficientPrivilege):
            con.execute("UPDATE alembic_version SET version_num = 'x'")


def test_the_readonly_role_only_reads(pg: Settings) -> None:  # T-SEC-008
    with _connect(pg, Role.READONLY) as con:
        assert con.execute("SELECT count(*) FROM pipeline_run").fetchone() is not None
        for sql in ("INSERT INTO lineage_edge VALUES ('a', 'b', 'dbt', now())",
                    "UPDATE incident SET title = 'x' WHERE false", "DELETE FROM lineage_edge WHERE false"):  # fmt: skip
            with pytest.raises(errors.InsufficientPrivilege):
                con.execute(sql)


def test_runs_incidents_and_dedup_through_the_app_role(pg: Settings) -> None:  # T-MON-006 on PostgreSQL
    tag = uuid.uuid4().hex[:8]
    first = record_run(pg, _run(tag), "load")
    second = record_run(pg, _run(tag, batch_id="B2"), "load")
    assert first.opened == second.opened
    with session(pg) as s:
        incident = s.get(Incident, first.opened[0])
        assert incident is not None and incident.occurrences == 2
        assert incident.opened_at.tzinfo is not None
        events = list(
            s.scalars(select(IncidentEvent.event_type).where(IncidentEvent.incident_id == incident.id))
        )
        assert events == ["opened", "recurred"]
        incidents.change(s, incident.id, "resolved", root_cause="test")


def test_a_reconciliation_mismatch_on_postgres(pg: Settings) -> None:  # T-ENG-035
    tag = uuid.uuid4().hex[:8]
    rec = record_run(pg, _run(tag, quarantined=0, counts=RunCounts(4, 2, 1, 0, 0)), "load")
    assert rec.status == "failed"
    with session(pg) as s:
        incident = s.get(Incident, rec.opened[0])
        assert incident is not None and (incident.rule_key, incident.severity) == (
            "reconciliation",
            "critical",
        )


def test_constraints_hold_on_postgres(pg: Settings) -> None:
    now = datetime.now(UTC)
    with pytest.raises(IntegrityError, match="ck_pipeline_run_reconciled"), session(pg) as s:
        s.add(PipelineRun(orchestrator_run_id="x", kind="load", asset_key="a", object_name="o", partition_key="b",
                          status="succeeded", started_at=now, ended_at=now, rows_in=3, rows_valid=1,
                          rows_quarantined=1, rows_deduplicated=0, rows_warned=0, duration_s=0, code_version="x",
                          contract_odcs_id="c", contract_version="1"))  # fmt: skip
    fp = uuid.uuid4().hex[:16]
    with session(pg) as s:
        s.add(Incident(fingerprint=fp, asset_key="a", rule_key="r", title="t", severity="high", status="open",
                       opened_at=now, last_seen_at=now, occurrences=1))  # fmt: skip
    with pytest.raises(IntegrityError, match="uq_incident_open_fingerprint"), session(pg) as s:
        s.add(Incident(fingerprint=fp, asset_key="a", rule_key="r", title="t", severity="high", status="open",
                       opened_at=now, last_seen_at=now, occurrences=1))  # fmt: skip


def test_registry_and_the_immutability_trigger_on_postgres(pg: Settings) -> None:  # T-CON-008
    name = f"r{uuid.uuid4().hex[:8]}"
    doc = contract_doc([prop("k", "INTEGER", required=True)], name=name)
    with session(pg) as s:
        done = registry.publish(s, make_contract(doc), str(doc))
    changed = contract_doc([prop("k", "INTEGER")], name=name)
    with pytest.raises(RegistryError), session(pg) as s:
        registry.publish(s, make_contract(changed), str(changed))
    with _connect(pg, Role.APP) as con, pytest.raises(errors.IntegrityConstraintViolation, match="immutable"):
        con.execute("UPDATE contract SET yaml = 'edited' WHERE id = %s", (done.contract_id,))
    with _connect(pg, Role.APP) as con:
        con.execute("UPDATE contract SET status = 'deprecated' WHERE id = %s", (done.contract_id,))


def test_lineage_walk_and_the_api_on_postgres(pg: Settings) -> None:
    edges = lineage.graph_edges(pg)
    with session(pg) as s:
        lineage.replace_edges(s, edges)
        down = dict(lineage.walk(s, "silver/engine_telemetry", "downstream"))
    assert "gold/ml_rul_features" in down
    with TestClient(create_app(pg)) as c:
        assert c.get("/api/v1/ready").json()["status"] == "ready"
        body = c.get("/api/v1/lineage", params={"asset": "silver/engine_telemetry"}).json()
        assert {"asset": "gold/fct_flight_cycle", "depth": 1} in body["downstream"]
        assert c.get("/api/v1/runs", params={"limit": 1}).status_code == 200
