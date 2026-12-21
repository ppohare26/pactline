"""Anomalies judged when a load run is recorded (FR-16; T-MON-003, T-MON-004)."""

from __future__ import annotations

from sqlalchemy import select

from pactline.config import Settings
from pactline.engine.runner import RunCounts, RunResult
from pactline.store.db import session
from pactline.store.models import CheckResult, Incident, IncidentEvent, MetricObservation
from pactline.store.runs import anomaly_config, record_run

ROWS = [100, 104, 97, 101, 99, 103, 98, 102, 100, 96, 105, 101, 99, 100]


def _result(rows: int, t50: float = 1400.0, i: int = 0, status: str = "succeeded") -> RunResult:
    return RunResult(
        f"r{i}", "c", "1.0.0", "t", f"B-{i:03d}", status, RunCounts(rows, rows, 0, 0, 0),
        profile={"null_rate:t50": 0.0, "mean:t50": t50 + (i % 5) - 2},
    )  # fmt: skip


def _history(settings: Settings, n: int = 14) -> None:
    for i in range(n):
        record_run(settings, _result(ROWS[i % len(ROWS)], i=i), "load")


def _anomaly_checks(run_id: int) -> list[tuple[str, bool | None]]:
    with session() as s:
        rows = s.scalars(
            select(CheckResult).where(CheckResult.run_id == run_id, CheckResult.check_kind == "anomaly")
        )
        return [(c.check_key, c.passed) for c in rows]


def test_profile_metrics_are_stored_with_the_run() -> None:
    rec = record_run(Settings(), _result(100), "load")
    with session() as s:
        metrics = dict(s.execute(select(MetricObservation.metric, MetricObservation.value).where(
            MetricObservation.run_id == rec.id)).all())  # fmt: skip
    assert (
        metrics["null_rate:t50"] == 0.0 and metrics["mean:t50"] == 1398.0 and metrics["rows_distinct"] == 100
    )


def test_no_anomaly_before_the_minimum_history() -> None:
    """T-MON-004."""
    settings = Settings()
    _history(settings, 13)
    rec = record_run(settings, _result(5, t50=600.0, i=99), "load")
    assert rec.opened == [] and _anomaly_checks(rec.id) == []


def test_a_volume_drop_opens_a_medium_incident_and_recovery_is_noted() -> None:
    """T-MON-003 (DQ-10), then the next normal hour adds `passed_again`."""
    settings = Settings()
    _history(settings)
    drop = record_run(settings, _result(20, i=50), "load")
    assert _anomaly_checks(drop.id) == [("anomaly:rows_distinct", False)]
    with session() as s:
        [incident] = s.scalars(select(Incident)).all()
        assert (incident.rule_key, incident.severity, incident.asset_key) == (
            "anomaly:rows_distinct",
            "medium",
            "silver/t",
        )
        assert "rows_distinct = 20, expected" in str(
            s.scalar(select(IncidentEvent.detail).where(IncidentEvent.incident_id == incident.id))
        )
    assert drop.opened == [incident.id]

    back = record_run(settings, _result(101, i=51), "load")
    assert _anomaly_checks(back.id) == [("anomaly:rows_distinct", True)]
    assert back.passed_again == [incident.id]


def test_a_unit_switch_flags_the_sensor_mean() -> None:
    """T-MON-003 (DQ-06): T50 in Celsius moves its batch mean far below the baseline."""
    settings = Settings()
    _history(settings)
    rec = record_run(settings, _result(100, t50=(1400 - 491.67) * 5 / 9, i=60), "load")
    assert _anomaly_checks(rec.id) == [("anomaly:mean:t50", False)]


def test_only_delivering_load_runs_are_judged_or_used_as_history() -> None:
    settings = Settings()
    _history(settings)
    replay = record_run(settings, _result(3, i=70), "replay")  # a replay of 3 rows is not a drop
    empty = record_run(settings, _result(0, i=71, status="no_delivery"), "load")
    assert replay.opened == [] and empty.opened == []
    normal = record_run(settings, _result(100, i=72), "load")  # baseline unchanged by the two above
    assert normal.opened == [] and _anomaly_checks(normal.id) == []


def test_anomaly_detection_can_be_turned_off() -> None:
    settings = Settings(anomaly_enabled=False)
    assert anomaly_config(settings) is None
    _history(settings)
    assert record_run(settings, _result(20, i=80), "load").opened == []
    assert anomaly_config(Settings(anomaly_k=4.0, anomaly_window=24, anomaly_min_history=10)) is not None


def test_a_redelivered_hour_is_not_a_volume_anomaly() -> None:
    """DQ-08: the second copy is deduplicated, so the distinct volume is normal."""
    settings = Settings()
    _history(settings)
    twice = _result(200, i=90)
    twice.counts = RunCounts(200, 100, 0, 100, 0)
    assert record_run(settings, twice, "load").opened == []


def test_a_blocked_batch_is_neither_judged_nor_history() -> None:
    settings = Settings()
    _history(settings)
    blocked = record_run(settings, _result(0, i=91, status="blocked"), "load")
    assert blocked.opened == [] and _anomaly_checks(blocked.id) == []
