"""Property-based tests: T-PROP-001 … T-PROP-003 (FR-06, FR-07, FR-10, NFR-05).

Hypothesis generates contracts (random subsets of rule types and thresholds) and batches (random
values including NULLs, duplicates, repeated keys) and checks the routing invariants.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta
from typing import Any

import duckdb
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from pactline.engine.runner import Engine
from tests.engine_helpers import contract_doc, load_table, make_contract, prop, seq_rule

COLS = {"e": "VARCHAR", "n": "INTEGER", "ts": "TIMESTAMP", "x": "DOUBLE", "s": "VARCHAR"}
T0 = datetime(2026, 1, 1)
SEQ = {"partitionBy": ["e"], "orderBy": "ts"}


@st.composite
def contracts(draw: st.DrawFn) -> Any:
    lo = draw(st.floats(-50, 0))
    hi = draw(st.floats(1, 50))
    x_opts = draw(
        st.sampled_from(
            [{}, {"minimum": lo}, {"maximum": hi}, {"minimum": lo, "maximum": hi}, {"exclusiveMinimum": lo}]
        )
    )
    props = [
        prop("e", "VARCHAR", required=True, primaryKey=True, primaryKeyPosition=1),
        prop("n", "INTEGER", required=True, primaryKey=True, primaryKeyPosition=2),
        prop("ts", "TIMESTAMP", required=draw(st.booleans())),
        prop("x", required=draw(st.booleans()), logicalTypeOptions=x_opts,
             customProperties=[{"property": "varyingByDesign", "value": True}]),
        prop("s", "VARCHAR", unique=draw(st.booleans()),
             **({"enum": [{"value": "a"}, {"value": "b"}]} if draw(st.booleans()) else {})),
    ]  # fmt: skip
    pool = [
        seq_rule("mono", draw(st.sampled_from(["error", "warning"])), ruleType="monotonic", column="n",
                 strict=draw(st.booleans()), lookbackRows=1, **SEQ),
        seq_rule("gap", "warning", ruleType="maxGap", column="n", maxGap=draw(st.integers(1, 3)), lookbackRows=1, **SEQ),
        seq_rule("roc", ruleType="rateOfChange", column="x", maxAbsDelta=draw(st.floats(1, 40)), lookbackRows=1, **SEQ),
        seq_rule("rel", ruleType="rateOfChange", column="x", relativeFactor=draw(st.floats(1.5, 20)),
                 window=draw(st.integers(3, 6)), lookbackRows=7, **SEQ),
        seq_rule("stuck", ruleType="stuckValue", columns=["x"], minRunLength=draw(st.integers(2, 5)),
                 tolerance=draw(st.sampled_from([0, 0.5])), lookbackRows=4, **SEQ),
        seq_rule("cr", draw(st.sampled_from(["error", "info"])), ruleType="conditionalRange", column="x",
                 unmatched=draw(st.sampled_from(["fail", "pass"])),
                 cases=[{"regime": "r", "when": [{"column": "n", "between": [0, 5]}], "minimum": lo}]),
        seq_rule("late", ruleType="lateArrival", eventTimeColumn="ts", allowedLateness="PT3H"),
        {"id": "vol", "type": "library", "metric": "rowCount", "mustBeGreaterThan": 0, "severity": "error"},
    ]  # fmt: skip
    rules = draw(st.lists(st.sampled_from(pool), unique_by=lambda r: r["id"], max_size=len(pool)))
    return make_contract(contract_doc(props, rules))


rows_strategy = st.lists(
    st.tuples(
        st.sampled_from(["E1", "E2", "E3"]),
        st.integers(1, 12),
        st.integers(0, 30),
        st.one_of(st.none(), st.floats(-60, 60, allow_nan=False), st.sampled_from([5.0, 5.0, 5.0])),
        st.one_of(st.none(), st.sampled_from(["a", "b", "c"])),
    ),
    max_size=40,
)


def _batch(rows: list[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
    return [(e, n, T0 + timedelta(hours=h), x, s) for e, n, h, x, s in rows]


def _snapshot(con: duckdb.DuckDBPyConnection) -> tuple[list[Any], list[Any]]:
    silver = sorted(
        con.execute('SELECT e, n, "_row_hash", "_warned_rules" FROM silver.t').fetchall(), key=str
    )
    quarantine = sorted(
        con.execute('SELECT e, n, "_row_hash", list_sort("_failed_rules") FROM quarantine.t').fetchall(),
        key=str,
    )
    return silver, quarantine


SETTINGS = settings(
    max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)


@SETTINGS
@given(contract=contracts(), first=rows_strategy, second=rows_strategy)
def test_compilation_always_executes_and_reconciles(contract: Any, first: Any, second: Any) -> None:
    """T-PROP-001 (compiles and runs) and T-PROP-002 (every row ends in exactly one place)."""
    with duckdb.connect() as con:
        engine = Engine(con)
        for rows in (first, first[: len(first) // 2] + second):  # second batch re-delivers part of the first
            load_table(con, "b", COLS, _batch(rows))
            r = engine.run(contract, "b")
            c = r.counts
            assert c.rows_in == len(rows)
            assert c.rows_in == c.rows_valid + c.rows_quarantined + c.rows_deduplicated
            assert c.rows_warned <= c.rows_valid
        silver_err = con.execute('SELECT count(*) FROM silver.t WHERE "_warned_rules" IS NULL').fetchone()
        assert silver_err == (0,)


@SETTINGS
@given(contract=contracts(), rows=rows_strategy, seed=st.integers(0, 2**16))
def test_shuffled_batch_routes_identically(contract: Any, rows: Any, seed: int) -> None:  # T-PROP-003
    batch = _batch(rows)
    shuffled = batch[:]
    random.Random(seed).shuffle(shuffled)  # noqa: S311 - test data, not security
    results = []
    for b in (batch, shuffled):
        with duckdb.connect() as con:
            load_table(con, "b", COLS, b)
            Engine(con).run(contract, "b", watermark=T0 + timedelta(hours=20))
            results.append(_snapshot(con))
    assert results[0] == results[1]
