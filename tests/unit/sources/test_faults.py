"""Fault scenarios (test plan §3): parsing, windows and the SQL each one applies."""

from __future__ import annotations

from datetime import date, datetime

import duckdb
import pytest

from pactline.pipelines.specs import REGISTRY, TELEMETRY, WORK_ORDERS
from pactline.sources import faults
from pactline.sources.faults import SCENARIOS, STUCK_COLUMN, T50, FaultError

DAY = date(2026, 1, 2)


def test_every_scenario_names_its_dq_id_and_expected_outcome() -> None:
    assert {s.dq for s in SCENARIOS.values()} >= {
        f"DQ-{n:02d}" for n in (4, 5, 6, 7, 8, 9, 10, 11, 16, 17, 18, 19)
    }
    assert all(s.summary and s.expected and s.partitions >= 1 for s in SCENARIOS.values())


@pytest.mark.parametrize(
    ("text", "start"),
    [
        ("dq06-unit-switch", datetime(2026, 1, 2, 10)),  # hourly default: 10:00 on the day
        ("dq06-unit-switch@2026-01-03", datetime(2026, 1, 3, 10)),
        ("dq06-unit-switch@2026-01-03T05", datetime(2026, 1, 3, 5)),
        ("dq11-missing-engine", DAY),
        ("dq11-missing-engine@2026-01-04T05", date(2026, 1, 4)),  # daily source: the hour is dropped
        ("cmms-new-type@2026-01-05", date(2026, 1, 5)),
    ],
)
def test_parse(text: str, start: object) -> None:
    assert faults.parse(text, DAY).start == start


@pytest.mark.parametrize("text", ["dq99-nope", "dq06-unit-switch@tomorrow", "dq06-unit-switch@2026-13-01"])
def test_parse_rejects_bad_input(text: str) -> None:
    with pytest.raises(FaultError):
        faults.parse(text, DAY)


def test_window_covers_only_its_source_and_partitions() -> None:
    outage = faults.parse("dq09-outage@2026-01-02T12", DAY)
    assert outage.end == datetime(2026, 1, 2, 18)
    assert outage.covers(TELEMETRY, datetime(2026, 1, 2, 12)) and outage.covers(
        TELEMETRY, datetime(2026, 1, 2, 17)
    )
    assert not outage.covers(TELEMETRY, datetime(2026, 1, 2, 18))
    assert not outage.covers(REGISTRY, DAY)
    reg = faults.parse("dq11-missing-engine", DAY)
    assert reg.end == date(2026, 1, 3) and reg.covers(REGISTRY, DAY) and not reg.covers(WORK_ORDERS, DAY)


@pytest.fixture
def con() -> duckdb.DuckDBPyConnection:
    c = duckdb.connect(":memory:")
    c.execute(
        f"CREATE TABLE src AS SELECT * FROM (VALUES ('E-1', 1, 1500.0::DOUBLE, 390.0::DOUBLE, 'routine_inspection'), "
        f"('E-2', 2, 1600.0::DOUBLE, 391.0::DOUBLE, 'engine_removal')) "
        f"t(engine_serial, cycle, {T50}, {STUCK_COLUMN}, work_order_type)"
    )
    c.execute("ALTER TABLE src ADD COLUMN event_time TIMESTAMP DEFAULT TIMESTAMP '2026-01-02 10:00:00'")
    c.execute("CREATE MACRO u(s) AS CASE WHEN s LIKE '%:1' THEN 0.1 ELSE 0.9 END")  # the simulation's hash
    return c


def _rows(con: duckdb.DuckDBPyConnection, fault: faults.Fault) -> tuple[list[str], list[tuple[object, ...]]]:
    rel = con.sql(fault.wrap("SELECT * FROM src"))
    return rel.columns, rel.order("engine_serial").fetchall()


def test_wraps_change_content_as_the_scenario_says(con: duckdb.DuckDBPyConnection) -> None:
    cols, rows = _rows(con, faults.parse("dq04-new-column", DAY))
    assert cols[-1] == "t99_vibration_ips" and rows[0][-1] == 0.001
    cols, _ = _rows(con, faults.parse("dq05-missing-column", DAY))
    assert T50 not in cols
    _, rows = _rows(con, faults.parse("dq06-unit-switch", DAY))
    assert rows[0][2] == pytest.approx(1500 - 459.67)
    _, rows = _rows(con, faults.parse("dq10-volume-drop", DAY))
    assert [r[0] for r in rows] == ["E-1"]
    _, rows = _rows(con, faults.parse("dq11-missing-engine", DAY).resolved("E-2"))
    assert [r[0] for r in rows] == ["E-1"]
    _, rows = _rows(con, faults.parse("dq07-stuck-sensor", DAY).resolved("E-1", 400.5))
    assert [r[3] for r in rows] == [400.5, 391.0]
    assert con.sql(faults.parse("dq19-type-change", DAY).wrap("SELECT * FROM src")).types[2] == "VARCHAR"
    _, rows = _rows(con, faults.parse("cmms-new-type", DAY))
    assert [r[4] for r in rows] == ["oil_analysis", "engine_removal"]
    _, rows = _rows(con, faults.parse("dq17-late-beyond-window", DAY).resolved("E-1"))
    assert [r[5].hour for r in rows] == [2, 10]  # 8 hours behind, beyond the 6 h window
    _, rows = _rows(con, faults.parse("dq16-cycle-reset", DAY).resolved("E-2"))
    assert [r[1] for r in rows] == [1, 1]  # E-2's counter restarts at 1
    _, rows = _rows(con, faults.parse("dq18-t50-spike", DAY).resolved("E-1"))
    assert [r[2] for r in rows] == [1650.0, 1600.0]
    for delivery_only in ("dq08-duplicate-batch", "dq09-outage"):
        assert faults.parse(delivery_only, DAY).wrap("SELECT 1") == "SELECT 1"


@pytest.mark.parametrize("engine", [None, "E-1'; DROP TABLE src; --"])
@pytest.mark.parametrize(
    "sid", ["dq11-missing-engine", "dq16-cycle-reset", "dq17-late-beyond-window", "dq18-t50-spike"]
)
def test_engine_scenarios_need_a_safe_resolved_engine(engine: str | None, sid: str) -> None:
    fault = faults.parse(sid, DAY)
    with pytest.raises(FaultError):
        (fault.resolved(engine) if engine else fault).wrap("SELECT 1")
