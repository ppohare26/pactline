"""Routing, severity, dedup, reconciliation and dataset checks:
T-ENG-030 … T-ENG-034, T-ENG-036 (FR-06 … FR-08, FR-10, FR-15; DQ-03, DQ-08)."""

from __future__ import annotations

from typing import Any

import duckdb
import pytest

from pactline.engine.runner import Engine, ReconciliationError, RunCounts
from tests.engine_helpers import contract_doc, failed_rules, make_contract, prop, run

COLS = {"k": "INTEGER", "v": "DOUBLE", "s": "VARCHAR"}


def _contract(quality: list[dict[str, Any]] | None = None) -> Any:
    return make_contract(
        contract_doc(
            [
                prop("k", "INTEGER", required=True, primaryKey=True, primaryKeyPosition=1),
                prop("v", required=True, logicalTypeOptions={"minimum": 0, "maximum": 10}),
                prop("s", "VARCHAR", enum=[{"value": "a"}, {"value": "b"}]),
            ],
            quality,
        )
    )


def test_row_failing_several_rules_lists_all(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-030
    run(con, _contract(), COLS, [(1, 99.0, "z")])
    assert failed_rules(con, "t", "k") == {1: ["t.s:enum", "t.v:range"]}


def test_quarantine_table_shape(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-031
    r = run(con, _contract(), COLS, [(1, 99.0, "a")], batch_id="B1")
    row = con.execute(
        'SELECT "_run_id", "_batch_id", "_failed_rules", "_quarantined_at", "_replay_status", "_replay_run_id", '
        'length("_row_hash") FROM quarantine.t'
    ).fetchone()
    assert row is not None
    assert row[0] == r.run_id and row[1] == "B1" and row[2] == ["t.v:range"]
    assert row[3] is not None and row[4] == "open" and row[5] is None and row[6] == 64


def test_silver_never_holds_error_failures(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-032
    run(con, _contract(), COLS, [(1, 1.0, "a"), (2, -1.0, "a"), (3, None, "b"), (4, 2.0, None)])
    assert sorted(r[0] for r in con.execute("SELECT k FROM silver.t").fetchall()) == [1, 4]
    cols = [c[0] for c in con.execute("DESCRIBE silver.t").fetchall()]
    assert "_failed_rules" not in cols


def test_severity_routing(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-033
    def rule(rid: str, sev: str) -> dict[str, Any]:
        return {
            "id": rid,
            "type": "custom",
            "engine": "pactline",
            "severity": sev,
            "implementation": {"ruleType": "conditionalRange", "column": "v", "unmatched": "fail",
                               "cases": [{"regime": "r", "when": [{"column": "v", "between": [100, 200]}], "minimum": 0}]},
        }  # fmt: skip

    c = _contract([rule("warn_rule", "warning"), rule("info_rule", "info")])
    r = run(con, c, COLS, [(1, 1.0, "a")])
    assert r.counts.rows_valid == 1 and r.counts.rows_quarantined == 0 and r.counts.rows_warned == 1
    assert con.execute('SELECT "_warned_rules" FROM silver.t').fetchone() == (["warn_rule"],)
    by_key = {x.key: x.failed_rows for x in r.rule_results}
    assert by_key["info_rule"] == 1  # recorded only
    assert not r.has_violations


def test_reconciliation_with_duplicates(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-034, DQ-03, DQ-08
    c = _contract()
    batch = [(1, 1.0, "a"), (2, 50.0, "a"), (3, 2.0, "b")]
    first = run(con, c, COLS, [*batch, (1, 1.0, "a")])  # exact duplicate inside the batch
    assert (first.counts.rows_in, first.counts.rows_valid, first.counts.rows_quarantined) == (4, 2, 1)
    assert first.counts.rows_deduplicated == 1 and first.counts.reconciled
    again = run(con, c, COLS, batch)  # the whole batch delivered twice
    assert again.counts.rows_deduplicated == 3 and again.counts.rows_valid == 0 and again.counts.reconciled
    assert con.execute("SELECT count(*) FROM quarantine.t").fetchone() == (1,)  # not re-quarantined


def test_reconciliation_counts_invariant() -> None:
    assert RunCounts(10, 6, 3, 1, 2).reconciled
    assert not RunCounts(10, 6, 3, 0, 0).reconciled
    assert not RunCounts(10, 6, 4, 0, 7).reconciled


def test_reconciliation_mismatch_rolls_back(
    con: duckdb.DuckDBPyConnection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(RunCounts, "reconciled", property(lambda self: False))
    with pytest.raises(ReconciliationError):
        run(con, _contract(), COLS, [(1, 1.0, "a"), (2, 50.0, "a")])
    assert con.execute("SELECT count(*) FROM silver.t").fetchone() == (0,)
    assert con.execute("SELECT count(*) FROM quarantine.t").fetchone() == (0,)


def _lib(rid: str, metric: str, op: str, value: Any, **extra: Any) -> dict[str, Any]:
    return {"id": rid, "type": "library", "metric": metric, op: value, "severity": "error", **extra}


@pytest.mark.parametrize(
    ("rule", "passed", "observed"),
    [
        (_lib("rc", "rowCount", "mustBeBetween", [2, 3]), True, 3.0),
        (_lib("rc2", "rowCount", "mustBeGreaterThan", 3), False, 3.0),
        (
            _lib("nv", "nullValues", "mustBeLessThan", 40, unit="percent", arguments={"properties": ["s"]}),
            True,
            33.33,
        ),
        (_lib("nv2", "nullValues", "mustBe", 0, arguments={"properties": ["s"]}), False, 1.0),
        (_lib("dv", "duplicateValues", "mustBe", 0, arguments={"properties": ["v"]}), False, 1.0),
        (
            _lib(
                "iv",
                "invalidValues",
                "mustBeLessOrEqualTo",
                0,
                arguments={"properties": ["s"], "validValues": ["a"]},
            ),
            False,
            1.0,
        ),
        (
            _lib("iv2", "invalidValues", "mustNotBe", 5, arguments={"properties": ["s"], "pattern": "[ab]"}),
            True,
            0.0,
        ),
        (
            _lib(
                "mv",
                "missingValues",
                "mustBeGreaterOrEqualTo",
                2,
                arguments={"properties": ["s"], "missingValues": ["b"]},
            ),
            True,
            2.0,
        ),
        (
            _lib(
                "mv2",
                "missingValues",
                "mustNotBeBetween",
                [1, 3],
                arguments={"properties": ["s"], "missingValues": []},
            ),
            False,
            1.0,
        ),
        (
            {
                "id": "q",
                "type": "sql",
                "query": "SELECT max(v) FROM ${object}",
                "mustBeLessThan": 5,
                "severity": "error",
            },
            True,
            2.0,
        ),
    ],
    ids=lambda x: x["id"] if isinstance(x, dict) else None,
)
def test_dataset_checks(
    con: duckdb.DuckDBPyConnection, rule: dict[str, Any], passed: bool, observed: float
) -> None:  # T-ENG-036
    r = run(con, _contract([rule]), COLS, [(1, 1.0, "a"), (2, 2.0, None), (3, 1.0, "b")])
    (d,) = r.dataset_results
    assert d.passed is passed, d
    assert d.observed == pytest.approx(observed, abs=0.01)
    assert r.has_violations is (not passed)


def test_dataset_checks_never_move_rows(con: duckdb.DuckDBPyConnection) -> None:
    r = run(con, _contract([_lib("rc", "rowCount", "mustBe", 100)]), COLS, [(1, 1.0, "a")])
    assert r.counts.rows_valid == 1 and r.failed_dataset_errors


def test_text_rules_are_not_executed(con: duckdb.DuckDBPyConnection) -> None:
    r = run(
        con,
        _contract([{"id": "doc", "type": "text", "description": "x", "severity": "info"}]),
        COLS,
        [(1, 1.0, "a")],
    )
    assert r.dataset_results[0].passed is None


def test_relation_name_is_validated(con: duckdb.DuckDBPyConnection) -> None:
    with pytest.raises(Exception, match="plain"):
        Engine(con).run(_contract(), "t; DROP TABLE x")


def test_contract_column_added_later_evolves_silver(con: duckdb.DuckDBPyConnection) -> None:
    run(con, _contract(), COLS, [(1, 1.0, "a")])
    doc = contract_doc(
        [
            prop("k", "INTEGER", required=True, primaryKey=True, primaryKeyPosition=1),
            prop("v", required=True),
            prop("s", "VARCHAR"),
            prop("extra", "VARCHAR"),
        ],
        version="1.1.0",
    )
    r = run(con, make_contract(doc), {**COLS, "extra": "VARCHAR"}, [(2, 1.0, "a", "x")])
    assert r.counts.rows_valid == 1
    assert con.execute("SELECT extra FROM silver.t ORDER BY k").fetchall() == [(None,), ("x",)]
