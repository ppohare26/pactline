"""Gateway simulator and synthetic registry/work orders (data-sources §2-§3, T-PIPE-010)."""

from __future__ import annotations

import dataclasses
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb
import pytest

from pactline.sources.simulation import BASES, SimConfig, Simulation, batch_id

CFG = SimConfig(days=3)
HOUR = datetime(2026, 1, 2, 14)


@pytest.fixture(scope="module")
def sim(cmapss_dir: Path) -> Simulation:
    return Simulation(cmapss_dir, CFG)


def _rows(data: bytes) -> list[tuple[object, ...]]:
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "batch.parquet"
        p.write_bytes(data)
        return duckdb.connect().execute(f"SELECT * FROM read_parquet('{p.as_posix()}')").fetchall()


def test_same_seed_and_partition_give_identical_bytes(cmapss_dir: Path, sim: Simulation) -> None:
    """T-PIPE-010: a fresh simulation renders byte-identical batch files."""
    again = Simulation(cmapss_dir, CFG)
    for render in (
        lambda s: s.render(s.telemetry_sql(), {"hour": HOUR}),
        lambda s: s.render(s.registry_sql(), {"day": date(2026, 1, 2), "start": CFG.start}),
        lambda s: s.render(s.work_orders_sql(), {"day": date(2026, 1, 2)}),
    ):
        assert render(sim) == render(again)


def test_a_different_seed_gives_a_different_feed(cmapss_dir: Path, sim: Simulation) -> None:
    other = Simulation(cmapss_dir, dataclasses.replace(CFG, seed=8))
    assert sim.render(sim.telemetry_sql(), {"hour": HOUR}) != other.render(
        other.telemetry_sql(), {"hour": HOUR}
    )


def test_batch_rows_belong_to_their_hour(sim: Simulation) -> None:
    rows = _rows(sim.render(sim.telemetry_sql(), {"hour": HOUR}))
    assert rows
    for r in rows:
        assert r[3] == batch_id(HOUR) == "GW-20260102T14"
        assert HOUR <= r[4] < HOUR + timedelta(hours=1)  # gateway_received_at in the hour
        assert r[2] <= r[4]  # flown before it arrived


def test_rows_are_shuffled_but_deterministically(sim: Simulation) -> None:
    rows = _rows(sim.render(sim.telemetry_sql(), {"hour": HOUR}))
    arrival = [r[4] for r in rows]
    assert arrival != sorted(arrival)  # out of order within the batch, as a real gateway


def test_only_hours_inside_the_window_are_delivered(sim: Simulation) -> None:
    rng = sim.query("SELECT min(received_at), max(received_at) FROM feed")[0]
    assert rng[0] >= CFG.go_live and rng[1] < CFG.end
    assert sim.render(sim.telemetry_sql(), {"hour": CFG.end}) == sim.render(
        sim.telemetry_sql(), {"hour": CFG.end + timedelta(hours=5)}
    )  # both empty


def test_event_times_increase_per_engine_and_lateness_stays_in_window(cmapss_dir: Path) -> None:
    s = Simulation(cmapss_dir, dataclasses.replace(CFG, late_rate=0.3))
    bad = s.query(
        "SELECT count(*) FROM (SELECT event_time, lag(event_time) OVER (PARTITION BY engine_serial "
        "ORDER BY cycle) AS prev FROM schedule) WHERE event_time <= prev"
    )[0][0]
    assert bad == 0
    delays = s.query(
        "SELECT max(received_at - event_time), count(*) FILTER (WHERE received_at - event_time > INTERVAL 1 HOUR) "
        "FROM schedule"
    )[0]
    assert delays[0] <= timedelta(hours=5) and delays[1] > 0  # late, but inside the 6 h window


def test_flights_per_day_and_stationary_fleet(sim: Simulation) -> None:
    k = sim.query("SELECT min(k), max(k) FROM engines")[0]
    assert k == (2, 6)
    per_day = [
        n for (n,) in sim.query("SELECT count(*) FROM feed GROUP BY CAST(received_at AS DATE) ORDER BY 1")
    ]
    assert max(per_day) < 1.5 * min(per_day)  # no ramp-up: engines already mid-life at go-live


def test_redelivery_is_seeded(cmapss_dir: Path) -> None:
    always = Simulation(cmapss_dir, dataclasses.replace(CFG, duplicate_batch_rate=1.0))
    never = Simulation(cmapss_dir, dataclasses.replace(CFG, duplicate_batch_rate=0.0))
    assert always.is_redelivered(HOUR) and not never.is_redelivered(HOUR)


def test_registry_lists_every_engine_every_day(sim: Simulation) -> None:
    n = sim.query("SELECT count(*) FROM engines")[0][0]
    for d in range(3):
        rows = _rows(
            sim.render(sim.registry_sql(), {"day": CFG.start + timedelta(days=d), "start": CFG.start})
        )
        assert len(rows) == n
        assert {r[4] for r in rows} <= set(BASES)
        assert all(r[5] <= r[1] for r in rows)  # installed before the snapshot (reg_install_before_snapshot)
        assert {r[6] for r in rows} <= {"in_shop", "in_service", "removed"}


def test_status_follows_the_flight_plan(sim: Simulation) -> None:
    serial, first = sim.query(
        "SELECT engine_serial, CAST(min(event_time) AS DATE) FROM schedule GROUP BY 1 "
        "HAVING min(event_time) > $start + INTERVAL 1 DAY ORDER BY 1 LIMIT 1",
        {"start": CFG.go_live},
    )[0]
    before = _rows(sim.render(sim.registry_sql(), {"day": first - timedelta(days=1), "start": CFG.start}))
    on = _rows(sim.render(sim.registry_sql(), {"day": first, "start": CFG.start}))
    assert next(r[6] for r in before if r[0] == serial) == "in_shop"
    assert next(r[6] for r in on if r[0] == serial) == "in_service"


def test_work_orders_are_change_records(sim: Simulation) -> None:
    rows = sim.query("SELECT work_order_id, status, opened_at, closed_at, updated_at FROM wo_changes")
    keys = {(r[0], r[4]) for r in rows}
    assert len(keys) == len(rows)  # (work_order_id, updated_at) is unique
    for _wid, status, opened, closed, updated in rows:
        assert updated >= opened
        assert (closed is not None) == (status == "closed")
        if closed is not None:
            assert closed >= opened
    removals = sim.query("SELECT count(*) FROM wo WHERE work_order_type = 'engine_removal'")[0][0]
    assert removals == sim.query("SELECT count(*) FROM engines")[0][0]
    ids = [
        r[0]
        for r in sim.query("SELECT work_order_id FROM wo ORDER BY opened_at, engine_serial, work_order_type")
    ]
    assert ids == sorted(ids) and all(len(i) == 11 for i in ids)


def test_daily_extract_holds_that_days_changes(sim: Simulation) -> None:
    day = date(2026, 1, 2)
    rows = _rows(sim.render(sim.work_orders_sql(), {"day": day}))
    assert rows and all(r[10].date() == day for r in rows)


@pytest.mark.parametrize(
    "bad",
    [{"days": 0}, {"days": 400}, {"late_rate": -0.1}, {"duplicate_batch_rate": 1.5}],
)
def test_config_is_validated(bad: dict[str, float]) -> None:
    with pytest.raises(ValueError, match="must be between"):
        SimConfig(**bad)  # type: ignore[arg-type]


def test_calendar_helpers() -> None:
    assert len(CFG.hours()) == 72 and CFG.hours()[0] == datetime(2026, 1, 1)
    assert CFG.dates()[-1] == date(2026, 1, 3)
