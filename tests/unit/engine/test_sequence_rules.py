"""Pactline extension rules: T-ENG-020 … T-ENG-029 (FR-06, FR-11; DQ-06, DQ-07, DQ-16 … DQ-18)."""

from __future__ import annotations

from typing import Any

import duckdb
import pytest

from pactline.engine.rules import CompileError, duration_minutes
from tests.engine_helpers import (
    contract_doc,
    failed_rules,
    hours,
    make_contract,
    prop,
    run,
    seq_rule,
    silver_keys,
)

SEQ = {"partitionBy": ["e"], "orderBy": "ts"}
COLS = {"e": "VARCHAR", "n": "INTEGER", "ts": "TIMESTAMP", "x": "DOUBLE"}


def _contract(*rules: dict[str, Any], varying: bool = True) -> Any:
    return make_contract(
        contract_doc(
            [
                prop("e", "VARCHAR", required=True, primaryKey=True, primaryKeyPosition=1),
                prop("n", "INTEGER", required=True, primaryKey=True, primaryKeyPosition=2),
                prop("ts", "TIMESTAMP", required=True),
                prop("x", customProperties=[{"property": "varyingByDesign", "value": varying}]),
            ],
            list(rules),
        )
    )


def _rows(
    xs: list[float | None], counters: list[int] | None = None, engine: str = "E1", start: int = 0
) -> list[tuple]:  # type: ignore[type-arg]
    counters = counters or list(range(start + 1, start + len(xs) + 1))
    return [(engine, n, hours(start + i), x) for i, (n, x) in enumerate(zip(counters, xs, strict=True))]


def test_monotonic_strict(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-020, DQ-16
    c = _contract(seq_rule("mono", column="n", strict=True, lookbackRows=1, ruleType="monotonic", **SEQ))
    run(con, c, COLS, _rows([0.0] * 5, counters=[1, 2, 2, 1, 5]))
    assert failed_rules(con, "t", "n") == {2: ["mono", "t.e+n:pk_conflict"], 1: ["mono", "t.e+n:pk_conflict"]}


def test_monotonic_reset_mid_life(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-020, DQ-16
    c = _contract(seq_rule("mono", column="n", lookbackRows=1, ruleType="monotonic", **SEQ))
    run(con, c, COLS, _rows([0.0] * 6, counters=[10, 11, 12, 1, 2, 3]))
    assert sorted(failed_rules(con, "t", "n")) == [1]  # only the reset row; 2, 3 increase again


def test_monotonic_non_strict(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-021
    c = _contract(seq_rule("mono", column="x", strict=False, lookbackRows=1, ruleType="monotonic", **SEQ))
    run(con, c, COLS, _rows([1.0, 1.0, 0.5, 2.0]))
    assert failed_rules(con, "t", "n") == {3: ["mono"]}


def test_max_gap_warning_passes_row(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-022
    c = _contract(seq_rule("gap", "warning", column="n", maxGap=1, lookbackRows=1, ruleType="maxGap", **SEQ))
    r = run(con, c, COLS, _rows([0.0] * 3, counters=[1, 2, 5]))
    assert r.counts.rows_valid == 3 and r.counts.rows_warned == 1
    assert con.execute('SELECT n FROM silver.t WHERE len("_warned_rules") > 0').fetchall() == [(5,)]


def test_rate_of_change_absolute(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-023
    c = _contract(seq_rule("roc", column="x", maxAbsDelta=5, lookbackRows=1, ruleType="rateOfChange", **SEQ))
    run(con, c, COLS, _rows([1.0, 2.0, 9.0, 9.5]))
    assert failed_rules(con, "t", "n") == {3: ["roc"]}


def _wiggle(n: int, base: float = 100.0) -> list[float | None]:
    return [base + (0.5 if i % 2 else -0.5) + i * 0.01 for i in range(n)]


def test_rate_of_change_relative_spike_only_flags_spike(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-024
    xs = _wiggle(30)
    xs[25] = 100.0 + 10 * 1.0 * 10  # ~10x the normal deviation, far beyond factor 5
    c = _contract(
        seq_rule(
            "roc", column="x", relativeFactor=5, window=10, lookbackRows=11, ruleType="rateOfChange", **SEQ
        )
    )
    run(con, c, COLS, _rows(xs))
    assert failed_rules(con, "t", "n") == {26: ["roc"]}  # the row after the spike is not flagged (D-006)


def test_rate_of_change_relative_needs_history(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-024
    xs = _wiggle(8)
    xs[5] = 500.0
    c = _contract(
        seq_rule(
            "roc", column="x", relativeFactor=5, window=10, lookbackRows=11, ruleType="rateOfChange", **SEQ
        )
    )
    run(con, c, COLS, _rows(xs))
    assert failed_rules(con, "t", "n") == {}  # fewer than `window` prior deltas: not evaluated


def test_stuck_value_flags_whole_run_per_column(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-025, DQ-07
    xs = _wiggle(10) + [42.0] * 6 + _wiggle(4)
    c = _contract(
        seq_rule("stuck", columns=["x"], minRunLength=5, lookbackRows=4, ruleType="stuckValue", **SEQ)
    )
    run(con, c, COLS, _rows(xs))
    got = failed_rules(con, "t", "n")
    assert sorted(got) == list(range(11, 17))
    assert set(map(tuple, got.values())) == {("stuck[x]",)}


def test_stuck_value_short_run_passes(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-025
    xs = _wiggle(10) + [42.0] * 4 + _wiggle(4)
    c = _contract(
        seq_rule("stuck", columns=["x"], minRunLength=5, lookbackRows=4, ruleType="stuckValue", **SEQ)
    )
    run(con, c, COLS, _rows(xs))
    assert failed_rules(con, "t", "n") == {}


def test_stuck_value_on_constant_channel_is_rejected_by_lint() -> None:  # T-ENG-026 (contract side)
    with pytest.raises(Exception, match="varyingByDesign"):
        _contract(
            seq_rule("stuck", columns=["x"], minRunLength=5, lookbackRows=4, ruleType="stuckValue", **SEQ),
            varying=False,
        )


def _regime_contract(unmatched: str = "fail") -> Any:
    rule = seq_rule(
        "t2",
        ruleType="conditionalRange",
        column="x",
        unmatched=unmatched,
        cases=[
            {
                "regime": "low",
                "when": [{"column": "alt", "between": [-0.5, 0.5]}],
                "minimum": 516,
                "maximum": 521,
            },
            {
                "regime": "high",
                "when": [{"column": "alt", "between": [41.5, 42.5]}],
                "minimum": 443,
                "maximum": 447,
            },
        ],
    )
    return make_contract(
        contract_doc(
            [
                prop("k", "INTEGER", required=True, primaryKey=True, primaryKeyPosition=1),
                prop("alt"),
                prop("x"),
            ],
            [rule],
        )
    )


def test_conditional_range(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-027, DQ-06
    rows = [
        (1, 0.0, 518.67),
        (2, 42.0, 445.0),
        (3, 42.0, 518.67),
        (4, 0.0, 15.0),
        (5, 20.0, 491.0),
        (6, 0.0, None),
    ]
    run(con, _regime_contract(), {"k": "INTEGER", "alt": "DOUBLE", "x": "DOUBLE"}, rows)
    assert sorted(failed_rules(con, "t", "k")) == [3, 4, 5]  # wrong regime, Celsius, unmatched


def test_conditional_range_unmatched_pass(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-027
    run(con, _regime_contract("pass"), {"k": "INTEGER", "alt": "DOUBLE", "x": "DOUBLE"}, [(5, 20.0, 491.0)])
    assert failed_rules(con, "t", "k") == {}


def test_late_arrival(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-028, DQ-17
    c = _contract(seq_rule("late", ruleType="lateArrival", eventTimeColumn="ts", allowedLateness="PT6H"))
    r1 = run(con, c, COLS, _rows([1.0], start=100))
    assert r1.watermark is None and r1.rule_results[-1].note
    r2 = run(con, c, COLS, [("E1", 200, hours(95), 1.0), ("E1", 201, hours(93), 1.0)])
    assert r2.watermark == hours(100)
    assert failed_rules(con, "t", "n") == {201: ["late"]}  # 7 h late; 5 h late is within the window


def test_explicit_watermark_overrides_silver(con: duckdb.DuckDBPyConnection) -> None:
    c = _contract(seq_rule("late", ruleType="lateArrival", eventTimeColumn="ts", allowedLateness="PT30M"))
    run(con, c, COLS, _rows([1.0]), watermark=hours(5))
    assert failed_rules(con, "t", "n") == {1: ["late"]}


def test_carry_in_context_is_used_but_never_routed(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-029
    c = _contract(seq_rule("mono", column="n", lookbackRows=1, ruleType="monotonic", **SEQ))
    run(con, c, COLS, _rows([0.0] * 3, counters=[1, 2, 3]))
    r = run(con, c, COLS, _rows([0.0, 0.0], counters=[3, 4], start=3))  # 3 repeats the published cycle 3
    assert failed_rules(con, "t", "n") == {3: ["mono", "t.e+n:pk_conflict"]}
    assert silver_keys(con, "t", "n") == [1, 2, 3, 4]
    assert r.counts.rows_in == 2 and r.counts.reconciled


def test_stuck_run_spanning_batches(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-029 + §4.2 limitation
    c = _contract(
        seq_rule("stuck", columns=["x"], minRunLength=5, lookbackRows=4, ruleType="stuckValue", **SEQ)
    )
    run(con, c, COLS, _rows(_wiggle(5) + [42.0] * 3))
    assert failed_rules(con, "t", "n") == {}
    run(con, c, COLS, _rows([42.0, 42.0, 7.0], start=8))
    assert sorted(failed_rules(con, "t", "n")) == [9, 10]  # earlier run rows stay published (documented)


def test_duration_parsing() -> None:
    assert duration_minutes("PT6H") == 360
    assert duration_minutes("PT1H30M") == 90
    with pytest.raises(CompileError):
        duration_minutes("PT")


def test_sequence_rule_on_text_column_is_a_compile_error(con: duckdb.DuckDBPyConnection) -> None:
    c = _contract(seq_rule("gap", column="e", maxGap=1, lookbackRows=1, ruleType="maxGap", **SEQ))
    with pytest.raises(CompileError, match="must be numeric"):
        run(con, c, COLS, _rows([1.0]))
