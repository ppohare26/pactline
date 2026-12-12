"""Partition scope (spec §9a): a partitioned run sees only earlier batches and replaces its own.

These guard T-PIPE-002 (rerun replaces atomically), DQ-01/DQ-02 (rerun and backfill give the
original result) and the latest-snapshot foreign key (DQ-11).
"""

from __future__ import annotations

from datetime import date

import duckdb
import pytest

from pactline.engine.runner import Engine
from pactline.engine.scope import Scope, ScopeError, Snapshot, own_rows, target_rows
from tests.engine_helpers import contract_doc, hours, load_table, make_contract, prop, seq_rule

COLS = {"k": "VARCHAR", "c": "INTEGER", "ts": "TIMESTAMP", "v": "DOUBLE"}
PRIOR = Scope(prior_only=True)


def _contract():  # type: ignore[no-untyped-def]
    doc = contract_doc(
        [
            prop("k", "VARCHAR", required=True, primaryKey=True, primaryKeyPosition=1),
            prop("c", "INTEGER", required=True, primaryKey=True, primaryKeyPosition=2),
            prop("ts", "TIMESTAMP", required=True),
            prop("v", "DOUBLE"),
        ],
        quality=[
            seq_rule(
                "mono",
                partitionBy=["k"],
                orderBy="ts",
                column="c",
                strict=True,
                lookbackRows=1,
                ruleType="monotonic",
            ),
            seq_rule("late", ruleType="lateArrival", eventTimeColumn="ts", allowedLateness="PT2H"),
        ],
    )
    return make_contract(doc)


def _run(con: duckdb.DuckDBPyConnection, rows: list[tuple[object, ...]], batch: str, scope: Scope = PRIOR):  # type: ignore[no-untyped-def]
    load_table(con, "batch_in", COLS, rows)
    return Engine(con).run(_contract(), "batch_in", batch_id=batch, scope=scope)


def _silver(con: duckdb.DuckDBPyConnection) -> list[tuple[object, ...]]:
    return con.execute('SELECT "_batch_id", k, c FROM silver.t ORDER BY 1, 2, 3').fetchall()


def test_rerun_replaces_the_batch_instead_of_duplicating(con: duckdb.DuckDBPyConnection) -> None:
    rows = [("a", 1, hours(0), 1.0), ("a", 2, hours(1), 2.0)]
    first = _run(con, rows, "B-01")
    again = _run(con, rows, "B-01")
    assert first.counts.rows_valid == again.counts.rows_valid == 2
    assert again.counts.rows_deduplicated == 0  # its own earlier copy is not context
    assert _silver(con) == [("B-01", "a", 1), ("B-01", "a", 2)]


def test_rerun_replaces_quarantined_rows_too(con: duckdb.DuckDBPyConnection) -> None:
    bad = [("a", 1, hours(0), 1.0), ("a", 1, hours(1), 9.0)]  # same key, different payload
    _run(con, bad, "B-01")
    _run(con, bad, "B-01")
    # Both conflicting rows are quarantined (spec §4.1); the rerun replaces them, not adds 2 more.
    assert con.execute("SELECT count(*) FROM quarantine.t").fetchone() == (2,)
    assert con.execute("SELECT count(*) FROM silver.t").fetchone() == (0,)


def test_rerun_of_an_earlier_batch_ignores_later_batches(con: duckdb.DuckDBPyConnection) -> None:
    b1 = [("a", 1, hours(0), 1.0)]
    b2 = [("a", 2, hours(5), 2.0)]
    _run(con, b1, "B-01")
    _run(con, b2, "B-02")
    # Rerunning B-01: B-02's later cycle and later watermark must not make cycle 1 late or
    # non-monotonic; the result equals the original run.
    again = _run(con, b1, "B-01")
    assert again.counts.rows_quarantined == 0
    assert again.watermark is None  # no earlier batch -> no watermark, as originally
    assert _silver(con) == [("B-01", "a", 1), ("B-02", "a", 2)]


def test_context_comes_only_from_earlier_batches(con: duckdb.DuckDBPyConnection) -> None:
    _run(con, [("a", 5, hours(0), 1.0)], "B-02")
    # An exact copy in a LATER batch is not context for B-01, but is for B-03.
    assert _run(con, [("a", 5, hours(0), 1.0)], "B-01").counts.rows_valid == 1
    assert _run(con, [("a", 5, hours(0), 1.0)], "B-03").counts.rows_deduplicated == 1
    # A later cycle with an earlier counter value fails monotonic against carried-in context.
    res = _run(con, [("a", 4, hours(2), 1.0)], "B-04")
    assert res.counts.rows_quarantined == 1


def test_watermark_is_as_of_earlier_batches(con: duckdb.DuckDBPyConnection) -> None:
    _run(con, [("a", 1, hours(10), 1.0)], "B-02")
    res = _run(con, [("b", 1, hours(0), 1.0)], "B-01")  # sorts before B-02
    assert res.watermark is None and res.counts.rows_quarantined == 0
    later = _run(con, [("c", 1, hours(5), 1.0)], "B-03")
    assert later.watermark == hours(10)
    assert later.counts.rows_quarantined == 1  # 5h older than the watermark, lateness 2h


def test_without_scope_the_engine_behaves_as_before(con: duckdb.DuckDBPyConnection) -> None:
    rows = [("a", 1, hours(0), 1.0)]
    _run(con, rows, "B-01", Scope())
    res = _run(con, rows, "B-01", Scope())
    assert res.counts.rows_deduplicated == 1  # unscoped: the stored copy is a duplicate
    assert len(_silver(con)) == 1


def test_blocked_rerun_keeps_the_previous_result(con: duckdb.DuckDBPyConnection) -> None:
    _run(con, [("a", 1, hours(0), 1.0)], "B-01")
    load_table(con, "batch_in", {"k": "VARCHAR", "ts": "TIMESTAMP"}, [("a", hours(0))])  # c missing
    res = Engine(con).run(_contract(), "batch_in", batch_id="B-01", scope=PRIOR)
    assert res.status == "blocked"
    assert _silver(con) == [("B-01", "a", 1)]


@pytest.mark.parametrize("bad", ["x'; DROP TABLE silver.t; --", "", "a" * 200, "B 01"])
def test_partitioned_batch_ids_are_validated(bad: str) -> None:
    with pytest.raises(ScopeError):
        own_rows("silver", "t", bad, PRIOR)


def test_unscoped_relations_are_plain_tables() -> None:
    assert own_rows("silver", "t", "anything at all", Scope()) == '"silver"."t"'
    assert target_rows("reg", Scope()) == '"silver"."reg"'


def _fk_contract():  # type: ignore[no-untyped-def]
    reg = contract_doc([prop("serial", "VARCHAR"), prop("snap", "DATE")], name="reg")
    tel = contract_doc(
        [
            prop("serial", "VARCHAR", required=True, relationships=[{"to": "reg.serial"}]),
            prop("c", "INTEGER"),
        ],
        name="tel",
    )
    return make_contract(tel, [reg])


def test_fk_checks_the_latest_snapshot_as_of_the_batch(con: duckdb.DuckDBPyConnection) -> None:
    con.execute("CREATE SCHEMA silver")
    con.execute("CREATE TABLE silver.reg (serial VARCHAR, snap DATE)")
    con.execute(
        "INSERT INTO silver.reg VALUES ('E1', DATE '2026-01-01'), ('E2', DATE '2026-01-01'), "
        "('E1', DATE '2026-01-02')"  # E2 dropped from the 2 January snapshot (DQ-11)
    )

    def run_as_of(day: date, batch: str) -> int:
        n = int(batch[-1]) * 10  # fresh values per run, so no row is a duplicate of an earlier one
        load_table(con, "batch_in", {"serial": "VARCHAR", "c": "INTEGER"}, [("E1", n), ("E2", n + 1)])
        scope = Scope(prior_only=True, snapshots={"reg": Snapshot("snap", day)})
        return (
            Engine(con).run(_fk_contract(), "batch_in", batch_id=batch, scope=scope).counts.rows_quarantined
        )

    assert run_as_of(date(2026, 1, 1), "T-1") == 0  # both engines in the 1 January snapshot
    assert run_as_of(date(2026, 1, 2), "T-2") == 1  # E2 is not in the latest snapshot
    fails = con.execute('SELECT serial, "_failed_rules" FROM quarantine.tel').fetchall()
    assert fails == [("E2", ["tel.serial:fk"])]
    # Without the snapshot restriction any snapshot counts, so the dropped engine passes.
    load_table(con, "batch_in", {"serial": "VARCHAR", "c": "INTEGER"}, [("E1", 3), ("E2", 4)])
    res = Engine(con).run(_fk_contract(), "batch_in", batch_id="T-3")
    assert (res.counts.rows_valid, res.counts.rows_quarantined) == (2, 0)
