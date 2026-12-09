"""Implicit row rules from property definitions: T-ENG-010 … T-ENG-019 (FR-06)."""

from __future__ import annotations

from datetime import datetime

import duckdb
import pytest

from pactline.engine.rules import CompileError
from tests.engine_helpers import contract_doc, failed_rules, make_contract, prop, run, silver_keys


def _one(con: duckdb.DuckDBPyConnection, p: dict, ptype: str, values: list) -> dict:  # type: ignore[type-arg]
    c = make_contract(
        contract_doc([prop("k", "INTEGER", required=True, primaryKey=True, primaryKeyPosition=1), p])
    )
    run(con, c, {"k": "INTEGER", p["name"]: ptype}, list(enumerate(values)))
    return failed_rules(con, "t", "k")


def test_required(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-010
    assert _one(con, prop("v", required=True), "DOUBLE", [1.0, None]) == {1: ["t.v:required"]}


def test_inclusive_range_boundaries_pass(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-011
    p = prop("v", logicalTypeOptions={"minimum": 0, "maximum": 10})
    assert _one(con, p, "DOUBLE", [0.0, 10.0, -0.1, 10.1]) == {2: ["t.v:range"], 3: ["t.v:range"]}


def test_exclusive_range_boundaries_fail(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-012
    p = prop("v", logicalTypeOptions={"exclusiveMinimum": 0, "exclusiveMaximum": 10})
    assert _one(con, p, "DOUBLE", [0.0, 5.0, 10.0]) == {0: ["t.v:range"], 2: ["t.v:range"]}


def test_timestamp_range(con: duckdb.DuckDBPyConnection) -> None:
    p = prop("ts", "TIMESTAMP", logicalTypeOptions={"minimum": "2026-01-01T00:00:00"})
    got = _one(con, p, "TIMESTAMP", [datetime(2026, 1, 2), datetime(2025, 12, 31)])
    assert got == {1: ["t.ts:range"]}


def test_pattern_is_full_match(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-013
    p = prop("s", "VARCHAR", logicalTypeOptions={"pattern": "[A-Z]{3}"})
    assert _one(con, p, "VARCHAR", ["ABC", "xABCx", "AB"]) == {1: ["t.s:pattern"], 2: ["t.s:pattern"]}


def test_length(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-014
    p = prop("s", "VARCHAR", logicalTypeOptions={"minLength": 2, "maxLength": 3})
    assert _one(con, p, "VARCHAR", ["a", "ab", "abcd"]) == {0: ["t.s:length"], 2: ["t.s:length"]}


def test_enum(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-015
    p = prop("s", "VARCHAR", enum=[{"value": "x"}, {"value": "y"}])
    assert _one(con, p, "VARCHAR", ["x", "z", None]) == {1: ["t.s:enum"]}


def test_unique_within_batch_and_against_silver(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-016
    c = make_contract(
        contract_doc(
            [
                prop("k", "INTEGER", required=True, primaryKey=True, primaryKeyPosition=1),
                prop("u", "VARCHAR", unique=True),
            ]
        )
    )
    cols = {"k": "INTEGER", "u": "VARCHAR"}
    run(con, c, cols, [(1, "a"), (2, "b"), (3, "b")])
    assert failed_rules(con, "t", "k") == {2: ["t.u:unique"], 3: ["t.u:unique"]}
    run(con, c, cols, [(4, "a"), (5, "c")])
    assert failed_rules(con, "t", "k")[4] == ["t.u:unique"]
    assert silver_keys(con, "t", "k") == [1, 5]


def test_pk_conflict_keeps_first_published_version(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-017
    c = make_contract(
        contract_doc([prop("k", "INTEGER", required=True, primaryKey=True, primaryKeyPosition=1), prop("v")])
    )
    cols = {"k": "INTEGER", "v": "DOUBLE"}
    run(con, c, cols, [(1, 1.0)])
    r = run(con, c, cols, [(1, 2.0), (2, 1.0)])
    assert failed_rules(con, "t", "k") == {1: ["t.k:pk_conflict"]}
    assert con.execute("SELECT v FROM silver.t WHERE k = 1").fetchall() == [(1.0,)]
    assert r.counts.rows_quarantined == 1


def test_pk_conflict_within_batch_quarantines_all_copies(con: duckdb.DuckDBPyConnection) -> None:
    c = make_contract(
        contract_doc([prop("k", "INTEGER", required=True, primaryKey=True, primaryKeyPosition=1), prop("v")])
    )
    run(con, c, {"k": "INTEGER", "v": "DOUBLE"}, [(1, 1.0), (1, 2.0), (2, 0.0)])
    assert con.execute("SELECT count(*) FROM quarantine.t WHERE k = 1").fetchone() == (2,)
    assert silver_keys(con, "t", "k") == [2]


def _registry(con: duckdb.DuckDBPyConnection, serials: list[str]) -> list[dict]:  # type: ignore[type-arg]
    con.execute("CREATE SCHEMA IF NOT EXISTS silver")
    con.execute("CREATE OR REPLACE TABLE silver.reg (serial VARCHAR)")
    con.executemany("INSERT INTO silver.reg VALUES (?)", [[s] for s in serials])
    return [contract_doc([prop("serial", "VARCHAR")], name="reg")]


def test_foreign_key(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-018, DQ-11
    others = _registry(con, ["E1"])
    doc = contract_doc(
        [
            prop("k", "INTEGER", required=True, primaryKey=True, primaryKeyPosition=1),
            prop("serial", "VARCHAR", relationships=[{"to": "reg.serial"}]),
        ]
    )
    run(
        con,
        make_contract(doc, others),
        {"k": "INTEGER", "serial": "VARCHAR"},
        [(1, "E1"), (2, "E9"), (3, None)],
    )
    assert failed_rules(con, "t", "k") == {2: ["t.serial:fk"]}


def test_foreign_key_target_missing_is_an_error(con: duckdb.DuckDBPyConnection) -> None:
    doc = contract_doc([prop("serial", "VARCHAR", relationships=[{"to": "reg.serial"}])])
    others = [contract_doc([prop("serial", "VARCHAR")], name="reg")]
    with pytest.raises(CompileError, match=r"silver\.reg does not exist"):
        run(con, make_contract(doc, others), {"serial": "VARCHAR"}, [("E1",)])


def test_null_in_optional_ranged_column_passes(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-019
    p = prop("v", logicalTypeOptions={"minimum": 0, "maximum": 1})
    assert _one(con, p, "DOUBLE", [None, 0.5]) == {}


def test_warning_severity_on_property(con: duckdb.DuckDBPyConnection) -> None:
    p = prop(
        "v",
        logicalTypeOptions={"maximum": 1},
        customProperties=[{"property": "pactlineSeverity", "value": "warning"}],
    )
    c = make_contract(
        contract_doc([prop("k", "INTEGER", required=True, primaryKey=True, primaryKeyPosition=1), p])
    )
    r = run(con, c, {"k": "INTEGER", "v": "DOUBLE"}, [(1, 5.0)])
    assert r.counts.rows_valid == 1 and r.counts.rows_warned == 1
    assert con.execute('SELECT "_warned_rules" FROM silver.t').fetchone() == (["t.v:range"],)
