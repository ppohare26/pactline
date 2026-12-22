"""Batch profile for anomaly baselines (FR-16): null rates and means of varying channels."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest

from pactline.contracts.loader import load_contracts
from pactline.engine.profile import is_numeric, profile_exprs
from tests.engine_helpers import contract_doc, make_contract, prop, run

COLS = {"k": "INTEGER", "v": "DOUBLE", "c": "DOUBLE", "s": "VARCHAR"}
VARYING = [{"property": "varyingByDesign", "value": True}]


def _contract() -> Any:
    return make_contract(
        contract_doc(
            [
                prop("k", "INTEGER", required=True, primaryKey=True, primaryKeyPosition=1),
                prop("v", customProperties=VARYING, logicalTypeOptions={"minimum": 0, "maximum": 10}),
                prop("c", customProperties=[{"property": "varyingByDesign", "value": False}]),
                prop("s", "VARCHAR", customProperties=VARYING),  # varying but not numeric: no mean
            ]
        )
    )


def test_profile_covers_every_row_received(con: duckdb.DuckDBPyConnection) -> None:
    # 4 rows: one duplicate, one failing the range rule, one null v. All count.
    rows = [(1, 2.0, 5.0, "a"), (1, 2.0, 5.0, "a"), (2, 99.0, 5.0, None), (3, None, 5.0, "b")]
    r = run(con, _contract(), COLS, rows)
    assert r.counts.rows_quarantined == 1 and r.counts.rows_deduplicated == 1
    assert r.profile == pytest.approx(
        {"null_rate:k": 0.0, "null_rate:v": 0.25, "null_rate:c": 0.0, "null_rate:s": 0.25,
         "mean:v": (2 + 2 + 99) / 3}
    )  # fmt: skip
    assert "profile" in r.phase_seconds


def test_an_empty_batch_has_no_profile(con: duckdb.DuckDBPyConnection) -> None:
    assert run(con, _contract(), COLS, []).profile == {}


def test_absent_optional_columns_count_as_null(con: duckdb.DuckDBPyConnection) -> None:
    r = run(con, _contract(), {"k": "INTEGER", "v": "DOUBLE"}, [(1, 1.0)])
    assert r.status == "succeeded"
    assert r.profile["null_rate:c"] == 1.0 and r.profile["null_rate:s"] == 1.0


def test_a_blocked_batch_has_no_profile(con: duckdb.DuckDBPyConnection) -> None:
    r = run(con, _contract(), {"v": "DOUBLE"}, [(1.0,)])  # required key column missing
    assert r.status == "blocked" and r.profile == {}


def test_telemetry_contract_watches_its_varying_sensors() -> None:
    obj = load_contracts(Path("contracts"))["engine_telemetry"].object("engine_telemetry")
    names = [n for n, _ in profile_exprs(obj)]
    means = {n.removeprefix("mean:") for n in names if n.startswith("mean:")}
    assert len([n for n in names if n.startswith("null_rate:")]) == len(obj.properties)
    assert means == {p.name for p in obj.properties if p.varying_by_design is True}
    assert "mean:t50_lpt_outlet_temp_r" in names and len(means) == 14


@pytest.mark.parametrize(("t", "ok"), [("DOUBLE", True), ("DECIMAL(9,2)", True), ("BIGINT", True),
                                       ("VARCHAR", False), ("TIMESTAMP", False)])  # fmt: skip
def test_is_numeric(t: str, ok: bool) -> None:
    assert is_numeric(t) is ok
