"""Median ± k·MAD anomaly verdicts (FR-16; T-MON-003, T-MON-004)."""

from __future__ import annotations

import pytest

from pactline.monitoring.anomaly import MAD_TO_SIGMA, floor_for, judge, watched

ROWS = [100.0, 104, 97, 101, 99, 103, 98, 102, 100, 96, 105, 101, 99, 100]


def test_no_verdict_before_the_minimum_history() -> None:
    """T-MON-004: even an extreme value is not judged on a short history."""
    v = judge("rows_distinct", 1.0, ROWS[:13], k=3.5, min_history=14)
    assert not v.judged and not v.anomalous
    assert v.lower is None and v.upper is None and v.deviation is None
    assert "13 runs of history, not judged yet" in v.describe()


def test_a_volume_drop_of_80_percent_is_an_anomaly() -> None:
    """T-MON-003 (DQ-10)."""
    v = judge("rows_distinct", 20.0, ROWS, k=3.5, min_history=14)
    assert v.judged and v.anomalous
    assert v.median == 100.0
    assert v.deviation is not None and v.deviation < -3.5
    assert v.describe().startswith("rows_distinct = 20, expected ")


def test_ordinary_variation_is_not_an_anomaly() -> None:
    for value in (95.0, 100.0, 106.0):
        assert not judge("rows_distinct", value, ROWS, 3.5, 14).anomalous


def test_scale_is_the_larger_of_mad_and_the_floor() -> None:
    wide = [float(x) for x in range(0, 140, 10)]  # MAD well above the 5% floor
    v = judge("rows_distinct", 65.0, wide, 3.5, 3)
    mad = sorted(abs(x - 65.0) for x in wide)[7 - 1 : 7 + 1]
    assert v.scale == pytest.approx(MAD_TO_SIGMA * sum(mad) / 2)
    flat = [100.0] * 20  # MAD 0: the floor decides
    assert judge("rows_distinct", 100.0, flat, 3.5, 14).scale == 5.0
    assert judge("rows_distinct", 117.0, flat, 3.5, 14).anomalous is False  # within 3.5 * 5
    assert judge("rows_distinct", 118.0, flat, 3.5, 14).anomalous is True


def test_floors_per_metric_family() -> None:
    assert floor_for("rows_distinct", 10.0) == 1.0
    assert floor_for("rows_distinct", 1000.0) == 50.0
    assert floor_for("null_rate:t50", 0.0) == 0.02
    assert floor_for("mean:t50", 1400.0) == pytest.approx(14.0)
    assert floor_for("mean:x", 0.0) == 1e-6


def test_a_null_rate_that_is_always_zero_tolerates_noise_but_not_a_jump() -> None:
    zeros = [0.0] * 30
    assert not judge("null_rate:t50", 0.05, zeros, 3.5, 14).anomalous
    assert judge("null_rate:t50", 0.10, zeros, 3.5, 14).anomalous


def test_a_unit_switch_moves_the_sensor_mean() -> None:
    """T-MON-003 (DQ-06): T50 in degrees Celsius instead of Rankine."""
    t50 = [1400.0 + d for d in (-6, 3, 1, -2, 5, 0, -4, 2, 4, -1, -3, 6, 1, -5)]
    v = judge("mean:t50", (1400.0 - 491.67) * 5 / 9, t50, 3.5, 14)
    assert v.anomalous


@pytest.mark.parametrize(
    ("metric", "expected"),
    [("rows_distinct", True), ("null_rate:t50", True), ("mean:t50", True), ("rows_valid", False),
     ("quarantine_rate", False), ("duration_s", False), ("sla:fresh", False)],
)  # fmt: skip
def test_watched_metrics(metric: str, expected: bool) -> None:
    assert watched(metric) is expected
