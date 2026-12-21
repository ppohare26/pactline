"""REST API: T-API-001, -002, -003, -006 and the routes of architecture §5 (FR-22). T-API-004 is test_fuzz."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pytest
from fastapi.testclient import TestClient

from pactline.config import Settings
from pactline.contracts.models import Severity
from pactline.engine.runner import Engine, RuleResult, RunCounts, RunResult
from pactline.store.db import session
from pactline.store.lineage import Edge, replace_edges
from pactline.store.runs import record_run
from tests.engine_helpers import make_contract
from tests.unit.api.conftest import KEY, WRITE, as_yaml, readings

V1 = "/api/v1"


def _run(n: int = 0, quarantined: int = 0, **kw: object) -> RunResult:
    base: dict[str, object] = {
        "run_id": f"r{n}", "contract_id": "test-readings", "contract_version": "1.0.0", "object_name": "readings",
        "batch_id": f"B{n}", "status": "succeeded", "counts": RunCounts(5, 5 - quarantined, quarantined, 0, 0),
        "rule_results": [RuleResult("readings.v:range", "v", "range", Severity.ERROR, quarantined)],
    }  # fmt: skip
    return RunResult(**(base | kw))  # type: ignore[arg-type]


# ---------------------------------------------------------------- T-API-001 health and OpenAPI
def test_health_ready_and_openapi(client: TestClient) -> None:
    assert client.get(f"{V1}/health").json()["status"] == "ok"
    ready = client.get(f"{V1}/ready")
    assert ready.status_code == 200 and ready.json()["status"] == "ready"
    spec = client.get(f"{V1}/openapi.json").json()
    paths = set(spec["paths"])
    assert all(p.startswith(V1) for p in paths)
    for route in ("/data-products", "/contracts", "/contracts/{odcs_id}", "/contracts/{odcs_id}/versions",
                  "/contracts/validate", "/contracts/diff", "/runs", "/runs/{run_id}", "/runs/{run_id}/checks",
                  "/quarantine", "/quarantine/{batch_id}/rows", "/quarantine/{batch_id}/replay",
                  "/quarantine/{batch_id}/discard", "/incidents", "/incidents/{incident_id}",
                  "/incidents/{incident_id}/timeline", "/lineage", "/alerts", "/chaos/scenarios",
                  "/chaos/{scenario}", "/chaos/jobs", "/chaos/jobs/{job_id}"):  # fmt: skip
        assert V1 + route in paths, route
    assert "X-API-Key" in str(spec["components"]["securitySchemes"])


def test_ready_is_503_when_the_store_is_unreachable(tmp_path: Path) -> None:
    from pactline.api.app import create_app

    broken = Settings(metadata_url="postgresql+psycopg://u:p@127.0.0.1:1/none")  # type: ignore[arg-type]
    with TestClient(create_app(broken), raise_server_exceptions=False) as c:
        r = c.get(f"{V1}/ready")
        assert r.status_code == 503 and r.json()["error"]["code"] == "not_ready"
        assert "p@" not in r.text  # never the password
        r = c.get(f"{V1}/runs")
        assert r.status_code == 503 and r.json()["error"]["code"] == "store_unavailable"


# ---------------------------------------------------------------- T-API-002 errors
def test_errors_use_the_envelope(client: TestClient) -> None:
    r = client.get(f"{V1}/runs/999")
    assert r.status_code == 404 and r.json() == {"error": {"code": "not_found", "message": "run 999 not found",
                                                           "details": None}}  # fmt: skip
    r = client.get(f"{V1}/runs", params={"limit": 0})
    body = r.json()["error"]
    assert r.status_code == 422 and body["code"] == "validation_error"
    assert body["details"][0]["loc"] == ["query", "limit"]
    r = client.get(f"{V1}/runs/abc")
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["path", "run_id"]
    assert client.get("/nowhere").json()["error"]["code"] == "not_found"
    assert client.delete(f"{V1}/runs").json()["error"]["code"] == "method_not_allowed"
    r = client.get(f"{V1}/runs", params={"cursor": "!!not-a-cursor"})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["query", "cursor"]


def test_an_unexpected_error_is_a_500_envelope_without_internals(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pactline.store import lineage

    def boom(*_a: object) -> None:
        raise RuntimeError("secret internals")

    monkeypatch.setattr(lineage, "walk", boom)
    r = client.get(f"{V1}/lineage", params={"asset": "x"})
    assert r.status_code == 500 and r.json()["error"]["code"] == "internal_error"
    assert "secret" not in r.text


# ---------------------------------------------------------------- T-API-006 pagination
def test_cursor_pagination_walks_every_run_once(client: TestClient, settings: Settings) -> None:
    for n in range(5):
        record_run(settings, _run(n), "load")
    seen, cursor, pages = [], None, 0
    while True:
        params: dict[str, object] = {"limit": 2} | ({"cursor": cursor} if cursor else {})
        body = client.get(f"{V1}/runs", params=params).json()
        seen += [r["id"] for r in body["items"]]
        pages += 1
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert pages == 3 and seen == sorted(seen, reverse=True) and len(set(seen)) == 5
    assert client.get(f"{V1}/runs", params={"limit": 201}).status_code == 422
    assert client.get(f"{V1}/runs", params={"kind": "replay"}).json()["items"] == []


# ---------------------------------------------------------------- T-API-003 write routes need the key
@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("post", "/contracts", {"yaml": "x"}),
        ("patch", "/incidents/1", {"status": "resolved"}),
        ("post", "/quarantine/1/replay", None),
        ("post", "/quarantine/1/discard", None),
    ],
)
def test_write_routes_need_a_valid_key(client: TestClient, method: str, path: str, body: object) -> None:
    call = getattr(client, method)
    kw = {"json": body} if body is not None else {}
    missing = call(V1 + path, **kw)
    assert missing.status_code == 401 and missing.json()["error"]["code"] == "unauthenticated"
    wrong = call(V1 + path, headers={"X-API-Key": KEY[:-1] + "X"}, **kw)
    assert wrong.status_code == 403 and wrong.json()["error"]["code"] == "forbidden"
    assert call(V1 + path, headers=WRITE, **kw).status_code not in (401, 403)


def test_writes_are_refused_when_no_key_is_configured(tmp_path: Path) -> None:
    from pactline.api.app import create_app

    with TestClient(create_app(Settings(api_key=None)), raise_server_exceptions=False) as c:  # type: ignore[arg-type]
        r = c.patch(f"{V1}/incidents/1", json={"status": "resolved"}, headers={"X-API-Key": "anything"})
        assert r.status_code == 403 and "not set" in r.json()["error"]["message"]
        assert c.get(f"{V1}/incidents").status_code == 200  # reads need no key


# ---------------------------------------------------------------- contracts
def test_publish_versions_diff_and_validate(client: TestClient) -> None:
    v1 = as_yaml(readings())
    r = client.post(f"{V1}/contracts", json={"yaml": v1}, headers=WRITE)
    assert r.status_code == 201 and r.json()["created"] and r.json()["rules"] > 0
    assert client.post(f"{V1}/contracts", json={"yaml": v1}, headers=WRITE).status_code == 200  # idempotent
    changed = as_yaml(readings(maximum=5))  # same version, other content: T-CON-008
    r = client.post(f"{V1}/contracts", json={"yaml": changed}, headers=WRITE)
    assert r.status_code == 409 and r.json()["error"]["code"] == "version_conflict"
    r = client.post(f"{V1}/contracts", json={"yaml": as_yaml(readings("1.1.0", maximum=5))}, headers=WRITE)
    assert r.status_code == 409 and "major" in r.json()["error"]["message"]  # breaking needs 2.0.0
    r = client.post(f"{V1}/contracts", json={"yaml": as_yaml(readings("1.1.0", maximum=20))}, headers=WRITE)
    assert r.status_code == 201 and r.json()["verdict"] == "non-breaking"
    r = client.post(f"{V1}/contracts", json={"yaml": "a: [unclosed"}, headers=WRITE)
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_contract"

    [listed] = client.get(f"{V1}/contracts").json()
    assert (listed["odcs_id"], listed["version"], listed["status"]) == ("test-readings", "1.1.0", "active")
    detail = client.get(f"{V1}/contracts/test-readings").json()
    assert "readings.v:range" in {r["rule_key"] for r in detail["rules"]} and detail["data_product"]
    versions = client.get(f"{V1}/contracts/test-readings/versions").json()
    assert [(v["version"], v["status"]) for v in versions["versions"]] == [
        ("1.1.0", "active"),
        ("1.0.0", "deprecated"),
    ]
    assert versions["changes"][0]["classification"] == "non_breaking"
    assert client.get(f"{V1}/contracts/nope").status_code == 404

    d = client.post(
        f"{V1}/contracts/diff", json={"old": v1, "new": as_yaml(readings("2.0.0", maximum=5))}
    ).json()
    assert d["breaking"] and d["verdict"] == "breaking" and d["changes"][0]["bc"] == "BC-06"
    ok = client.post(f"{V1}/contracts/validate", json={"yaml": v1}).json()
    assert ok == {"valid": True, "id": "test-readings", "version": "1.0.0", "problems": []}
    bad = client.post(f"{V1}/contracts/validate", json={"yaml": "kind: nope"}).json()
    assert not bad["valid"] and bad["problems"]


# ---------------------------------------------------------------- runs, incidents and data products
def test_runs_checks_incidents_and_the_lifecycle(client: TestClient, settings: Settings) -> None:
    rec = record_run(settings, _run(1, quarantined=2), "load")
    run = client.get(f"{V1}/runs/{rec.id}").json()
    assert (run["kind"], run["rows_quarantined"], run["asset_key"]) == ("load", 2, "silver/readings")
    checks = client.get(f"{V1}/runs/{rec.id}/checks").json()["items"]
    assert {c["check_kind"] for c in checks} == {"rule", "reconciliation"}
    assert client.get(f"{V1}/runs/999/checks").status_code == 404

    [incident] = client.get(f"{V1}/incidents", params={"status": "open"}).json()["items"]
    iid = incident["id"]
    assert (incident["rule_key"], incident["severity"]) == ("readings.v:range", "high")
    r = client.patch(f"{V1}/incidents/{iid}", json={"status": "acknowledged"}, headers=WRITE)
    assert r.status_code == 200 and r.json()["acknowledged_at"]
    r = client.patch(
        f"{V1}/incidents/{iid}", json={"status": "resolved", "root_cause": "bad sensor"}, headers=WRITE
    )
    assert r.json()["status"] == "resolved" and r.json()["root_cause"] == "bad sensor"
    r = client.patch(f"{V1}/incidents/{iid}", json={"status": "acknowledged"}, headers=WRITE)
    assert r.status_code == 409 and r.json()["error"]["code"] == "invalid_transition"
    assert client.patch(f"{V1}/incidents/999", json={"status": "resolved"}, headers=WRITE).status_code == 404
    assert (
        client.patch(f"{V1}/incidents/{iid}", json={}, headers=WRITE).json()["status"] == "resolved"
    )  # no-op
    assert client.get(f"{V1}/incidents/{2**63}").status_code == 422  # beyond any id
    r = client.patch(f"{V1}/incidents/{iid}", json={"status": "open"}, headers=WRITE)
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["body", "status"]
    events = [e["event_type"] for e in client.get(f"{V1}/incidents/{iid}/timeline").json()]
    assert events == ["opened", "acknowledged", "resolved"]


def test_reliability_score_per_data_product(client: TestClient, settings: Settings) -> None:
    client.post(f"{V1}/contracts", json={"yaml": as_yaml(readings())}, headers=WRITE)
    for n in range(3):
        record_run(settings, _run(n), "load")
    record_run(settings, _run(9, quarantined=1), "load")  # an error rule failed
    record_run(settings, _run(10), "replay")  # replays do not count
    record_run(settings, _run(11, quarantined=1), "gold_check", asset="gold/readings")  # gold checks do
    [product] = client.get(f"{V1}/data-products").json()
    assert product["contracts"] == ["test-readings"] and product["runs_considered"] == 5
    assert product["reliability_score"] == 0.6


# ---------------------------------------------------------------- quarantine: rows, replay, discard
def _check_batch(settings: Settings, batch: str, rows: str) -> None:
    contract = make_contract(readings())
    with duckdb.connect(str(settings.warehouse_path)) as con:
        con.execute(f"CREATE OR REPLACE TABLE batch_in AS SELECT * FROM (VALUES {rows}) t(k, v)")
        result = Engine(con).run(contract, "batch_in", batch_id=batch)
    record_run(settings, result, "check")


def test_quarantine_rows_replay_and_auto_resolve(client: TestClient, settings: Settings) -> None:
    client.post(f"{V1}/contracts", json={"yaml": as_yaml(readings())}, headers=WRITE)
    _check_batch(settings, "B1", "(1, 1.0), (2, 99.0), (3, 50.0)")
    [batch] = client.get(f"{V1}/quarantine").json()["items"]
    assert (batch["table_ref"], batch["batch_id"], batch["row_count"]) == ("readings", "B1", 2)
    rows = client.get(f"{V1}/quarantine/{batch['id']}/rows", params={"limit": 1}).json()["rows"]
    assert len(rows) == 1 and rows[0]["_failed_rules"] == ["readings.v:range"]
    assert client.get(f"{V1}/quarantine/{batch['id']}/rows", params={"limit": 101}).status_code == 422
    [incident] = client.get(f"{V1}/incidents").json()["items"]

    client.post(f"{V1}/contracts", json={"yaml": as_yaml(readings("1.1.0", maximum=100))}, headers=WRITE)
    r = client.post(f"{V1}/quarantine/{batch['id']}/replay", headers=WRITE)
    body = r.json()
    assert r.status_code == 200, body
    assert (body["contract_version"], body["rows_replayed"], body["rows_still_quarantined"]) == (
        "1.1.0",
        2,
        0,
    )
    assert body["batch"]["status"] == "replayed" and body["incidents_resolved"] == [incident["id"]]
    events = [e["event_type"] for e in client.get(f"{V1}/incidents/{incident['id']}/timeline").json()]
    assert events[-1] == "auto_resolved"
    assert client.post(f"{V1}/quarantine/{batch['id']}/replay", headers=WRITE).status_code == 409
    with duckdb.connect(str(settings.warehouse_path)) as con:
        assert con.execute("SELECT count(*) FROM silver.readings").fetchone() == (3,)


def test_a_partial_replay_keeps_the_incident_open(client: TestClient, settings: Settings) -> None:
    client.post(f"{V1}/contracts", json={"yaml": as_yaml(readings())}, headers=WRITE)
    _check_batch(settings, "B1", "(1, 99.0), (2, 500.0)")
    [batch] = client.get(f"{V1}/quarantine").json()["items"]
    client.post(f"{V1}/contracts", json={"yaml": as_yaml(readings("1.1.0", maximum=100))}, headers=WRITE)
    body = client.post(f"{V1}/quarantine/{batch['id']}/replay", headers=WRITE).json()
    assert (body["rows_replayed"], body["rows_still_quarantined"], body["incidents_resolved"]) == (1, 1, [])
    [incident] = client.get(f"{V1}/incidents").json()["items"]
    assert incident["status"] == "open"


def test_discard_marks_rows_and_the_batch(client: TestClient, settings: Settings) -> None:
    _check_batch(settings, "B1", "(1, 99.0)")
    [batch] = client.get(f"{V1}/quarantine").json()["items"]
    r = client.post(f"{V1}/quarantine/{batch['id']}/discard", headers=WRITE)
    assert (
        r.status_code == 200
        and r.json()["rows_discarded"] == 1
        and r.json()["batch"]["status"] == "discarded"
    )
    assert client.get(f"{V1}/quarantine").json()["items"] == []
    assert len(client.get(f"{V1}/quarantine", params={"all": True}).json()["items"]) == 1
    assert client.post(f"{V1}/quarantine/{batch['id']}/discard", headers=WRITE).status_code == 409
    assert client.get(f"{V1}/quarantine/{batch['id']}/rows").json()["rows"] == []
    with duckdb.connect(str(settings.warehouse_path)) as con:
        assert con.execute("SELECT _replay_status FROM quarantine.readings").fetchall() == [("discarded",)]


def test_replay_of_an_unregistered_check_table_is_refused(client: TestClient, settings: Settings) -> None:
    _check_batch(settings, "B1", "(1, 99.0)")
    [batch] = client.get(f"{V1}/quarantine").json()["items"]
    r = client.post(f"{V1}/quarantine/{batch['id']}/replay", headers=WRITE)
    assert r.status_code == 409 and r.json()["error"]["code"] == "no_contract"


def test_a_locked_warehouse_is_503_not_500(client: TestClient, settings: Settings) -> None:
    _check_batch(settings, "B1", "(1, 99.0)")
    [batch] = client.get(f"{V1}/quarantine").json()["items"]
    import multiprocessing as mp

    ctx = mp.get_context("spawn")  # one context for the events and the process (Linux defaults to fork)
    ready, stop = ctx.Event(), ctx.Event()
    proc = ctx.Process(target=_hold, args=(str(settings.warehouse_path), ready, stop))
    proc.start()
    try:
        assert ready.wait(30)
        r = client.get(f"{V1}/quarantine/{batch['id']}/rows")
        assert r.status_code == 503 and r.json()["error"]["code"] == "warehouse_busy"
    finally:
        stop.set()
        proc.join(30)


def _hold(path: str, ready: object, stop: object) -> None:
    with duckdb.connect(path):
        ready.set()  # type: ignore[attr-defined]
        stop.wait(30)  # type: ignore[attr-defined]


# ---------------------------------------------------------------- lineage
def test_an_incident_lists_its_blast_radius(client: TestClient, settings: Settings) -> None:  # T-MON-008
    from pactline.store.lineage import graph_edges

    with session(settings) as s:
        replace_edges(s, graph_edges(settings))
    res = _run(1, quarantined=1, object_name="engine_telemetry", contract_id="pactline-engine-telemetry",
               rule_results=[RuleResult("engine_telemetry.egt:range", "egt", "range", Severity.ERROR, 1)])  # fmt: skip
    iid = record_run(settings, res, "load").opened[0]
    radius = client.get(f"{V1}/incidents/{iid}").json()["blast_radius"]
    gold = {"gold/fct_flight_cycle", "gold/ml_rul_features", "gold/agg_asset_health_daily", "gold/dim_date"}
    assert gold <= set(radius) and all(a.startswith("gold/") for a in radius)


def test_lineage_walks_both_ways(client: TestClient, settings: Settings) -> None:
    edges = [Edge("bronze/a", "silver/a", "dagster"), Edge("silver/a", "gold/f", "dbt"),
             Edge("gold/f", "gold/ml", "dbt"), Edge("bronze/b", "silver/b", "dagster")]  # fmt: skip
    with session(settings) as s:
        replace_edges(s, edges)
    body = client.get(f"{V1}/lineage", params={"asset": "silver/a"}).json()
    assert body["upstream"] == [{"asset": "bronze/a", "depth": 1}]
    assert body["downstream"] == [{"asset": "gold/f", "depth": 1}, {"asset": "gold/ml", "depth": 2}]
    assert len(body["edges"]) == 3  # silver/b's branch is not part of it
    assert client.get(f"{V1}/lineage", params={"asset": "nope"}).status_code == 404
    assert client.get(f"{V1}/lineage").status_code == 422


def test_timestamps_are_returned(client: TestClient, settings: Settings) -> None:
    rec = record_run(settings, _run(1), "load")
    started = datetime.fromisoformat(client.get(f"{V1}/runs/{rec.id}").json()["started_at"])
    assert started.replace(tzinfo=UTC) <= datetime.now(UTC)
