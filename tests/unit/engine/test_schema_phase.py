"""Phase 1 schema checks: T-ENG-001 … T-ENG-005 (FR-05; DQ-04, DQ-05, DQ-19)."""

from __future__ import annotations

import duckdb

from pactline.contracts.types import duckdb_type_to_canonical, is_compatible
from tests.engine_helpers import contract_doc, make_contract, prop, run

COLS = {"id": "VARCHAR", "v": "DOUBLE", "note": "VARCHAR"}


def _contract(mode: str | None = None):  # type: ignore[no-untyped-def]
    custom = [{"property": "schemaFailureMode", "value": mode}] if mode else None
    return make_contract(
        contract_doc(
            [
                prop("id", "VARCHAR", required=True, primaryKey=True, primaryKeyPosition=1),
                prop("v", "DOUBLE", required=True),
                prop("note", "VARCHAR"),
            ],
            custom=custom,
        )
    )


def _counts(con: duckdb.DuckDBPyConnection) -> tuple[int, int]:
    s = con.execute("SELECT count(*) FROM silver.t").fetchone()
    q = con.execute("SELECT count(*) FROM quarantine.t").fetchone()
    assert s and q
    return int(s[0]), int(q[0])


def test_missing_required_column_blocks_batch(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-001, DQ-05
    r = run(con, _contract(), {"id": "VARCHAR", "note": "VARCHAR"}, [("a", "x")])
    assert r.status == "blocked"
    assert [f.key for f in r.schema_findings if f.blocking] == ["t.v:schema.missing_required"]
    assert _counts(con) == (0, 0)
    assert r.has_violations


def test_missing_optional_column_warns_and_is_null(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-002
    r = run(con, _contract(), {"id": "VARCHAR", "v": "DOUBLE"}, [("a", 1.0)])
    assert r.status == "succeeded"
    assert [(f.kind, f.blocking) for f in r.schema_findings] == [("missing_optional", False)]
    assert con.execute("SELECT note FROM silver.t").fetchall() == [(None,)]


def test_incompatible_type_blocks_batch(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-003, DQ-19
    r = run(con, _contract(), {"id": "VARCHAR", "v": "VARCHAR", "note": "VARCHAR"}, [("a", "1.0", None)])
    assert r.status == "blocked"
    assert [f.key for f in r.schema_findings] == ["t.v:schema.type_mismatch"]
    assert _counts(con) == (0, 0)


def test_widening_type_is_accepted(con: duckdb.DuckDBPyConnection) -> None:
    r = run(con, _contract(), {"id": "VARCHAR", "v": "INTEGER", "note": "VARCHAR"}, [("a", 3, None)])
    assert r.status == "succeeded" and not r.schema_findings
    assert con.execute("SELECT v FROM silver.t").fetchall() == [(3.0,)]


def test_extra_column_is_drift_not_carried(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-004, DQ-04
    r = run(con, _contract(), {**COLS, "new_sensor": "DOUBLE"}, [("a", 1.0, None, 9.9)])
    assert r.status == "succeeded"
    assert [(f.kind, f.column) for f in r.schema_findings] == [("drift_extra", "new_sensor")]
    cols = [c[0] for c in con.execute("DESCRIBE silver.t").fetchall()]
    assert "new_sensor" not in cols
    assert _counts(con) == (1, 0)


def test_audit_columns_are_not_drift(con: duckdb.DuckDBPyConnection) -> None:
    r = run(con, _contract(), {**COLS, "_ingested_at": "TIMESTAMP"}, [("a", 1.0, None, None)])
    assert not r.schema_findings


def test_quarantine_all_mode(con: duckdb.DuckDBPyConnection) -> None:  # T-ENG-005
    r = run(con, _contract("quarantineAll"), {"id": "VARCHAR", "note": "VARCHAR"}, [("a", None), ("b", None)])
    assert r.status == "succeeded"
    assert r.counts.rows_quarantined == 2 and r.counts.reconciled
    rules = con.execute('SELECT DISTINCT "_failed_rules" FROM quarantine.t').fetchall()
    assert rules == [(["t.v:schema.missing_required"],)]
    assert _counts(con) == (0, 2)


def test_type_compatibility_table() -> None:
    assert is_compatible("INTEGER", "BIGINT")
    assert is_compatible("BIGINT", "DOUBLE")
    assert not is_compatible("DOUBLE", "INTEGER")
    assert not is_compatible("VARCHAR", "DOUBLE")
    assert is_compatible("DATE", "TIMESTAMP")
    assert duckdb_type_to_canonical("VARCHAR(10)") == "VARCHAR"
    assert duckdb_type_to_canonical("DECIMAL(18,3)") == "DOUBLE"
    assert duckdb_type_to_canonical("TIMESTAMP WITH TIME ZONE") is None
    assert duckdb_type_to_canonical("STRUCT(a INTEGER)") is None
