"""The stuck-value rule against a plain-Python reference (T-ENG-025, DQ-07, performance report §2).

The engine finds runs with window functions; this checks it flags exactly the rows the definition
does, on random sequences with NULLs, values within and beyond the tolerance, several partitions,
and runs at the start and end of a partition.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import duckdb
from hypothesis import given, settings
from hypothesis import strategies as st

from pactline.engine.runner import Engine
from tests.engine_helpers import contract_doc, load_table, make_contract, prop, seq_rule

COLS = {"e": "VARCHAR", "n": "INTEGER", "ts": "TIMESTAMP", "x": "DOUBLE"}
T0 = datetime(2026, 1, 1)
# 1.0 and 1.4 are within a 0.5 tolerance of each other; 2.0 is not within it of either.
VALUES = st.sampled_from([1.0, 1.4, 2.0, None])


def expected_stuck(xs: list[float | None], min_run: int, tol: float) -> set[int]:
    """Indexes in a run of `min_run` or more values, each within `tol` of the one before.

    A NULL value is never part of a run, and the value after a NULL starts a new one."""
    out: set[int] = set()
    start = 0
    for i in range(1, len(xs) + 1):
        prev, cur = xs[i - 1], xs[i] if i < len(xs) else None
        if i == len(xs) or cur is None or prev is None or abs(cur - prev) > tol:
            if xs[start] is not None and i - start >= min_run:
                out.update(range(start, i))
            start = i
    return out


@settings(max_examples=150, deadline=None)
@given(
    series=st.lists(st.lists(VALUES, min_size=1, max_size=14), min_size=1, max_size=3),
    min_run=st.integers(2, 5),
    tol=st.sampled_from([0, 0.5]),
)
def test_stuck_value_matches_the_reference(
    series: list[list[float | None]], min_run: int, tol: float
) -> None:
    contract = make_contract(
        contract_doc(
            [
                prop("e", "VARCHAR", required=True, primaryKey=True, primaryKeyPosition=1),
                prop("n", "INTEGER", required=True, primaryKey=True, primaryKeyPosition=2),
                prop("ts", "TIMESTAMP", required=True),
                prop("x", customProperties=[{"property": "varyingByDesign", "value": True}]),
            ],
            [
                seq_rule(
                    "stuck", ruleType="stuckValue", columns=["x"], minRunLength=min_run, tolerance=tol,
                    lookbackRows=min_run - 1, partitionBy=["e"], orderBy="ts",
                )
            ],
        )
    )  # fmt: skip
    rows: list[tuple[Any, ...]] = []
    want: set[tuple[str, int]] = set()
    for p, xs in enumerate(series):
        engine = f"E{p}"
        rows += [(engine, i, T0 + timedelta(hours=i), x) for i, x in enumerate(xs)]
        want |= {(engine, i) for i in expected_stuck(xs, min_run, tol)}
    con = duckdb.connect()
    try:
        load_table(con, "batch_in", COLS, rows)
        Engine(con).run(contract, "batch_in")
        got = {(e, n) for e, n in con.execute("SELECT e, n FROM quarantine.t").fetchall()}
    finally:
        con.close()
    assert got == want
