"""Replay (FR-09, spec §8): T-ENG-040, T-ENG-041, T-ENG-042 and DQ-14."""

from __future__ import annotations

from typing import Any

import duckdb
import pytest

from pactline.contracts.models import Contract
from pactline.engine.replay import NOTHING_TO_REPLAY, open_rows, replay
from pactline.engine.runner import Engine, ReconciliationError, RunResult
from pactline.engine.scope import Scope
from tests.engine_helpers import contract_doc, hours, make_contract, prop, run, seq_rule

COLS = {"k": "VARCHAR", "c": "INTEGER", "ts": "TIMESTAMP", "v": "DOUBLE"}


def _contract(maximum: float, version: str) -> Contract:
    return make_contract(
        contract_doc(
            [
                prop("k", "VARCHAR", required=True, primaryKey=True, primaryKeyPosition=1),
                prop("c", "INTEGER", required=True, primaryKey=True, primaryKeyPosition=2),
                prop("ts", "TIMESTAMP", required=True),
                prop(
                    "v",
                    "DOUBLE",
                    logicalTypeOptions={"maximum": maximum},
                ),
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
            ],
            version=version,
        )
    )


STRICT, LOOSE = _contract(10, "1.0.0"), _contract(30, "1.1.0")


def _status(con: duckdb.DuckDBPyConnection) -> list[tuple[Any, ...]]:
    return con.execute(
        'SELECT k, c, "_replay_status", "_failed_rules" FROM quarantine.t ORDER BY k, c'
    ).fetchall()


def _silver(con: duckdb.DuckDBPyConnection) -> list[tuple[Any, ...]]:
    return con.execute('SELECT k, c, "_batch_id" FROM silver.t ORDER BY k, c').fetchall()


def _load(con: duckdb.DuckDBPyConnection, batch: str = "B-01", **kw: Any) -> RunResult:
    rows = [("a", 1, hours(0), 5.0), ("a", 2, hours(1), 20.0), ("b", 1, hours(0), 50.0)]
    return run(con, STRICT, COLS, rows, batch_id=batch, **kw)


def test_rows_that_now_pass_move_to_silver_once(con: duckdb.DuckDBPyConnection) -> None:
    """T-ENG-040 / DQ-14: replay after a contract fix."""
    first = _load(con)
    assert first.counts.rows_quarantined == 2
    res = replay(Engine(con), LOOSE, "B-01")
    assert res.contract_version == "1.1.0"
    c = res.counts
    assert (c.rows_in, c.rows_valid, c.rows_quarantined, c.rows_deduplicated) == (2, 1, 1, 0)
    assert c.reconciled
    assert _silver(con) == [("a", 1, "B-01"), ("a", 2, "B-01")]
    replayed = con.execute(
        'SELECT "_replay_run_id" FROM quarantine.t WHERE "_replay_status" = \'replayed\''
    ).fetchall()
    assert replayed == [(res.run_id,)]
    silver_run = con.execute('SELECT "_run_id" FROM silver.t WHERE c = 2').fetchone()
    assert silver_run == (res.run_id,)


def test_repeating_a_replay_is_a_no_op(con: duckdb.DuckDBPyConnection) -> None:
    """T-ENG-041: the same replay twice leaves silver unchanged."""
    _load(con)
    replay(Engine(con), LOOSE, "B-01")
    silver, status = _silver(con), _status(con)
    again = replay(Engine(con), LOOSE, "B-01")
    assert again.counts.rows_valid == 0 and again.counts.rows_quarantined == 1
    assert _silver(con) == silver and _status(con) == status


def test_rows_that_still_fail_stay_open_with_updated_rules(con: duckdb.DuckDBPyConnection) -> None:
    """T-ENG-042: b/1 (v=50) is still above the new maximum of 30."""
    _load(con)
    before = {(k, c): rules for k, c, _, rules in _status(con)}
    res = replay(Engine(con), LOOSE, "B-01")
    after = {(k, c): (st, rules) for k, c, st, rules in _status(con)}
    assert after[("b", 1)][0] == "open" and after[("a", 2)][0] == "replayed"
    assert after[("b", 1)][1] == before[("b", 1)]  # same rule, re-evaluated
    assert {r.key: r.failed_rows for r in res.rule_results if r.failed_rows} == {"t.v:range": 1}


def test_nothing_open_means_nothing_to_replay(con: duckdb.DuckDBPyConnection) -> None:
    run(con, STRICT, COLS, [("a", 1, hours(0), 5.0)], batch_id="B-01")
    res = replay(Engine(con), LOOSE, "B-01")
    assert res.status == NOTHING_TO_REPLAY and res.counts.rows_in == 0
    assert replay(Engine(con), LOOSE, "missing-batch").status == NOTHING_TO_REPLAY


def test_unchanged_contract_moves_nothing(con: duckdb.DuckDBPyConnection) -> None:
    _load(con)
    res = replay(Engine(con), STRICT, "B-01")
    assert (res.counts.rows_valid, res.counts.rows_quarantined) == (0, 2)
    assert open_rows(Engine(con), "t", "B-01") == 2


def test_rows_already_published_are_not_published_twice(con: duckdb.DuckDBPyConnection) -> None:
    _load(con)
    # The producer re-sent a/2 correctly in a later batch, and it was published from there.
    con.execute(
        "INSERT INTO silver.t BY NAME SELECT k, c, ts, v, 'B-02' AS \"_batch_id\", 'r2' AS \"_run_id\", "
        '"_row_hash", CAST([] AS VARCHAR[]) AS "_warned_rules" FROM quarantine.t WHERE c = 2'
    )
    res = replay(Engine(con), LOOSE, "B-01")
    assert res.counts.rows_deduplicated == 1 and res.counts.reconciled
    assert [r for r in _silver(con) if r[:2] == ("a", 2)] == [("a", 2, "B-02")]
    assert {(k, c): st for k, c, st, _ in _status(con)}[("a", 2)] == "replayed"


def test_partition_replay_sees_only_earlier_batches(con: duckdb.DuckDBPyConnection) -> None:
    """A later batch with a lower cycle for the same asset would break monotonicity if replay
    looked at it; the original run did not see it, so neither does the replay."""
    prior = Scope(prior_only=True)
    _load(con, "B-01", scope=prior)
    run(con, STRICT, COLS, [("a", 0, hours(5), 1.0)], batch_id="B-02", scope=prior)
    res = replay(Engine(con), LOOSE, "B-01", scope=prior)
    assert res.counts.rows_valid == 1
    assert ("a", 2, "B-01") in _silver(con)


def test_a_rerun_after_replay_reaches_the_same_silver(con: duckdb.DuckDBPyConnection) -> None:
    """Spec §9a: replayed rows keep their batch id, so rerunning the partition under the fixed
    contract re-derives them instead of losing or duplicating them."""
    prior = Scope(prior_only=True)
    _load(con, "B-01", scope=prior)
    replay(Engine(con), LOOSE, "B-01", scope=prior)
    after_replay = _silver(con)
    rows = [("a", 1, hours(0), 5.0), ("a", 2, hours(1), 20.0), ("b", 1, hours(0), 50.0)]
    run(con, LOOSE, COLS, rows, batch_id="B-01", scope=prior)
    assert _silver(con) == after_replay


def test_a_failed_reconciliation_rolls_the_replay_back(
    con: duckdb.DuckDBPyConnection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _load(con)
    status = _status(con)

    def broken(self: Engine, result: RunResult) -> None:
        raise ReconciliationError("forced")

    monkeypatch.setattr(Engine, "check_reconciliation", broken)
    with pytest.raises(ReconciliationError):
        replay(Engine(con), LOOSE, "B-01")
    assert _status(con) == status and _silver(con) == [("a", 1, "B-01")]


def test_rule_counts_are_per_batch_when_batches_share_a_run_id(con: duckdb.DuckDBPyConnection) -> None:
    """D-020: `pactline replay` replays every open batch under one run id; each result counts only
    its own batch's still-open rows."""
    run(con, STRICT, COLS, [("a", 1, hours(0), 50.0)], batch_id="B-01")
    run(con, STRICT, COLS, [("b", 1, hours(0), 60.0), ("c", 1, hours(0), 70.0)], batch_id="B-02")
    first = replay(Engine(con), STRICT, "B-01", run_id="same")
    second = replay(Engine(con), STRICT, "B-02", run_id="same")
    assert {r.key: r.failed_rows for r in first.rule_results if r.failed_rows} == {"t.v:range": 1}
    assert {r.key: r.failed_rows for r in second.rule_results if r.failed_rows} == {"t.v:range": 2}
