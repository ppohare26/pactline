"""SQL safety: T-SEC-001 … T-SEC-005 (NFR-07, DQ-15)."""

from __future__ import annotations

from typing import Any

import duckdb
import pytest

from pactline.engine.sandbox import SandboxError, run_sql_rule, validate_select
from pactline.engine.sql import UnsafeIdentifierError, q
from tests.engine_helpers import contract_doc, failed_rules, make_contract, prop, run

COLS = {"k": "INTEGER", "s": "VARCHAR"}


@pytest.mark.parametrize("name", ['a"; DROP TABLE x; --', "A", "1abc", "a b", "a" * 64, ""])
def test_unsafe_identifiers_never_reach_sql(name: str) -> None:  # T-SEC-001
    with pytest.raises(UnsafeIdentifierError):
        q(name)


def test_identifier_injection_rejected_at_lint() -> None:  # T-SEC-001
    with pytest.raises(Exception, match="not a safe identifier"):
        make_contract(contract_doc([prop('x"); DROP TABLE silver.t; --', "VARCHAR")]))


def test_values_with_quotes_are_bound(con: duckdb.DuckDBPyConnection) -> None:  # T-SEC-002
    nasty = "a'); DROP TABLE silver.t; --"
    c = make_contract(
        contract_doc(
            [
                prop("k", "INTEGER", required=True, primaryKey=True, primaryKeyPosition=1),
                prop("s", "VARCHAR", enum=[{"value": nasty}, {"value": "o'brien"}],
                     logicalTypeOptions={"pattern": "^[^;]*'?[^;]*$|^a'\\);.*$"}),
            ]
        )
    )  # fmt: skip
    r = run(con, c, COLS, [(1, nasty), (2, "o'brien"), (3, "x")])
    assert failed_rules(con, "t", "k") == {3: ["t.s:enum"]}
    assert r.counts.rows_valid == 2
    assert con.execute("SELECT count(*) FROM silver.t").fetchone() == (2,)  # table still there


def _sql_contract(query: str) -> Any:
    return make_contract(
        contract_doc(
            [
                prop("k", "INTEGER", required=True, primaryKey=True, primaryKeyPosition=1),
                prop("s", "VARCHAR"),
            ],
            [{"id": "q", "type": "sql", "query": query, "mustBe": 0, "severity": "error"}],
        )
    )


@pytest.mark.parametrize(
    "query",
    [
        "DELETE FROM silver.t",
        "DROP TABLE silver.t",
        "INSERT INTO silver.t VALUES (1, 'x')",
        "CREATE TABLE evil AS SELECT 1",
        "COPY (SELECT 1) TO 'evil.csv'",
        "ATTACH 'evil.duckdb'",
        "UPDATE silver.t SET s = 'x'",
    ],
)
def test_sql_rule_cannot_write(con: duckdb.DuckDBPyConnection, query: str) -> None:  # T-SEC-003, DQ-15
    r = run(con, _sql_contract(query), COLS, [(1, "a")])
    (d,) = r.dataset_results
    assert d.passed is None and "rejected" in d.detail
    assert con.execute("SELECT count(*) FROM silver.t").fetchone() == (1,)


@pytest.mark.parametrize(
    "query", ["SELECT 1; SELECT 2", "SELECT 1; DROP TABLE silver.t", "PRAGMA version", "SET threads = 1"]
)
def test_sql_rule_must_be_a_single_select(con: duckdb.DuckDBPyConnection, query: str) -> None:  # T-SEC-004
    r = run(con, _sql_contract(query), COLS, [(1, "a")])
    assert r.dataset_results[0].passed is None
    assert "rejected" in r.dataset_results[0].detail


def test_sql_rule_cannot_read_files_or_the_warehouse(con: duckdb.DuckDBPyConnection, tmp_path: Any) -> None:
    secret = tmp_path / "secret.csv"
    secret.write_text("a\n1\n")
    for query in (f"SELECT count(*) FROM read_csv('{secret}')", "SELECT count(*) FROM silver.t"):
        r = run(con, _sql_contract(query), COLS, [(1, "a")])
        assert r.dataset_results[0].passed is None, query
        assert "failed" in r.dataset_results[0].detail, r.dataset_results[0].detail


def test_slow_sql_rule_times_out(con: duckdb.DuckDBPyConnection) -> None:  # T-SEC-005
    con.execute("CREATE TABLE rows_t AS SELECT 1 AS k")
    slow = "SELECT count(*) FROM range(100000000) a, range(100000000) b WHERE a.range + b.range = -1"
    with pytest.raises(SandboxError, match="timed out"):
        run_sql_rule(con, "rows_t", ["k"], slow, timeout_s=0.3)


def test_sql_rule_must_return_one_number(con: duckdb.DuckDBPyConnection) -> None:
    con.execute("CREATE TABLE rows_t AS SELECT 1 AS k UNION ALL SELECT 2")
    with pytest.raises(SandboxError, match="one row"):
        run_sql_rule(con, "rows_t", ["k"], "SELECT k FROM ${object}", 5)
    with pytest.raises(SandboxError, match="number"):
        run_sql_rule(con, "rows_t", ["k"], "SELECT 'x'", 5)
    assert run_sql_rule(con, "rows_t", ["k"], "SELECT NULL", 5) == 0.0


def test_parse_errors_are_rejected(con: duckdb.DuckDBPyConnection) -> None:
    with pytest.raises(SandboxError, match="rejected"):
        validate_select(con, "SELEC 1")


def test_only_object_placeholder_is_allowed() -> None:
    with pytest.raises(Exception, match="placeholder"):
        _sql_contract("SELECT count(*) FROM ${table}")
