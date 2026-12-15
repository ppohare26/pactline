"""Replay a quarantined batch against the current contract (FR-09, spec §8).

The batch is re-evaluated as it was originally seen: its published silver rows plus its open
quarantine rows, with the same context (earlier batches for a time partition, every other batch
otherwise; `engine.scope`). Only the open quarantine rows are routed:

* rows that now pass are inserted into silver once and marked `replayed`;
* rows that are already published (same key and payload in silver) are marked `replayed` and
  counted as deduplicated, so nothing reaches silver twice;
* rows that still fail stay `open`, with `_failed_rules` and `_warned_rules` updated.

Repeating a replay is a no-op: replayed rows are no longer open, and rows that still fail get the
same verdict again. Everything happens in one transaction with a reconciliation check, as in a
normal run (`rows_in = valid + quarantined + deduplicated` over the replayed rows).
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime

from pactline.contracts.models import Contract
from pactline.engine import query
from pactline.engine.runner import Engine, EngineError, RuleResult, RunCounts, RunResult
from pactline.engine.schema import describe
from pactline.engine.scope import Scope
from pactline.engine.sql import Params, q, qualified
from pactline.engine.warehouse import contract_columns, ensure_layers

NOTHING_TO_REPLAY = "nothing_to_replay"


def open_rows(engine: Engine, object_name: str, batch_id: str) -> int:
    row = engine.con.execute(
        f"SELECT count(*) FROM {qualified('quarantine', object_name)} "
        'WHERE "_batch_id" = $b AND "_replay_status" = \'open\'',
        {"b": batch_id},
    ).fetchone()
    return int(row[0]) if row else 0


def replay(
    engine: Engine,
    contract: Contract,
    batch_id: str,
    *,
    object_name: str | None = None,
    run_id: str | None = None,
    scope: Scope | None = None,
    watermark: datetime | None = None,
) -> RunResult:
    """Replay the open quarantined rows of `batch_id`. `scope` should match the original run:
    `Scope(prior_only=True, ...)` for a pipeline partition (default: `Scope(others_only=True)`)."""
    started = time.perf_counter()
    con = engine.con
    obj = contract.object(object_name)
    scope = scope or Scope(others_only=True)
    run_id = run_id or uuid.uuid4().hex
    result = RunResult(run_id, contract.id, contract.version, obj.name, batch_id, "succeeded", RunCounts())
    ensure_layers(con, obj)
    candidates = open_rows(engine, obj.name, batch_id)
    if candidates == 0:
        result.status = NOTHING_TO_REPLAY
        result.duration_s = time.perf_counter() - started
        return result

    tmp = f"_pl_{uuid.uuid4().hex[:12]}"
    src, cand, stage, rows, evaluated = (f"{tmp}_{n}" for n in ("src", "cand", "stage", "rows", "eval"))
    columns = contract_columns(obj)
    cols = ", ".join(q(c) for c in obj.column_names)
    quarantine, silver = qualified("quarantine", obj.name), qualified("silver", obj.name)
    is_open = '{a}"_batch_id" = $b AND {a}"_replay_status" = \'open\''
    try:
        con.execute(
            f"CREATE TEMP TABLE {q(src)} AS SELECT {cols} FROM {quarantine} WHERE {is_open.format(a='')} "
            f'UNION ALL SELECT {cols} FROM {silver} WHERE "_batch_id" = $b',
            {"b": batch_id},
        )
        # The candidates' identities, hashed exactly as the stage hashes them.
        hash_expr = query.row_hash_expr(columns, "_q", set(obj.column_names), lenient=False)
        con.execute(
            f'CREATE TEMP TABLE {q(cand)} AS SELECT _q.rowid AS "_qid", {hash_expr} AS "_h" '
            f"FROM {quarantine} _q WHERE {is_open.format(a='_q.')}",
            {"b": batch_id},
        )
        params = Params()
        present = set(describe(con, q(src)))
        con.execute(
            f"CREATE TEMP TABLE {q(stage)} AS "
            + query.stage_sql(columns, q(src), present, obj.primary_key, params, batch_id),
            params.values,
        )
        compiled = engine.evaluate_batch(obj, stage, rows, evaluated, watermark, result, scope)
        _route(engine, obj.name, cols, cand, rows, evaluated, run_id, batch_id, result)
    finally:
        for t in (src, cand, stage, rows, evaluated):
            con.execute(f"DROP TABLE IF EXISTS {q(t)}")

    failures = dict(
        con.execute(
            f'SELECT r, count(*) FROM (SELECT unnest("_failed_rules" || "_warned_rules") AS r '
            f'FROM {quarantine} WHERE "_replay_run_id" = $run AND {is_open.format(a="")}) GROUP BY r',
            {"run": run_id, "b": batch_id},
        ).fetchall()
    )
    result.rule_results = [
        RuleResult(r.key, r.source_id, r.kind, r.severity, int(failures.get(r.key, 0)), r.note)
        for r in compiled
    ]
    result.duration_s = time.perf_counter() - started
    return result


def _route(
    engine: Engine,
    table: str,
    cols: str,
    cand: str,
    rows: str,
    evaluated: str,
    run_id: str,
    batch_id: str,
    result: RunResult,
) -> None:
    con = engine.con
    quarantine, silver = qualified("quarantine", table), qualified("silver", table)
    verdicts = (
        f'SELECT c."_qid", e.* FROM {q(cand)} c JOIN {q(evaluated)} e '
        f'ON e."_row_hash" = c."_h" AND NOT e."_is_context"'
    )
    published = f'SELECT c."_qid" FROM {q(cand)} c JOIN {q(rows)} r ON r."_row_hash" = c."_h" WHERE r."_dup"'
    con.begin()
    try:
        con.execute(
            f'INSERT INTO {silver} BY NAME SELECT {cols}, $b AS "_batch_id", $run AS "_run_id", '
            f'"_row_hash", "_warned_rules" FROM ({verdicts}) WHERE len("_failed_rules") = 0',
            {"b": batch_id, "run": run_id},
        )
        con.execute(
            f'UPDATE {quarantine} SET "_replay_status" = \'replayed\', "_replay_run_id" = $run '
            f'WHERE rowid IN (SELECT "_qid" FROM ({verdicts}) WHERE len("_failed_rules") = 0 '
            f"UNION ALL {published})",
            {"run": run_id},
        )
        con.execute(
            f'UPDATE {quarantine} AS _t SET "_failed_rules" = v."_failed_rules", '
            f'"_warned_rules" = v."_warned_rules", "_replay_run_id" = $run '
            f'FROM ({verdicts}) v WHERE _t.rowid = v."_qid" AND len(v."_failed_rules") > 0',
            {"run": run_id},
        )
        counts = con.execute(
            f"SELECT (SELECT count(*) FROM {q(cand)}), "
            f'count(*) FILTER (WHERE len("_failed_rules") = 0), '
            f'count(*) FILTER (WHERE len("_failed_rules") > 0), '
            f'count(*) FILTER (WHERE len("_failed_rules") = 0 AND len("_warned_rules") > 0), '
            f"(SELECT count(*) FROM ({published})) FROM ({verdicts})"
        ).fetchone()
        if counts is None:  # pragma: no cover - an aggregate always returns one row
            raise EngineError("could not count replayed rows")
        c = result.counts
        c.rows_in, c.rows_valid, c.rows_quarantined, c.rows_warned, c.rows_deduplicated = map(int, counts)
        engine.check_reconciliation(result)
        con.commit()
    except BaseException:
        con.rollback()
        raise
