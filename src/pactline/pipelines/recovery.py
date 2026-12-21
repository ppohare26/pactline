"""Quarantine inspection and replay for the pipeline tables (FR-09; `pactline quarantine`, `pactline replay`).

Replay uses the contract as it is now in the contracts folder. A pipeline batch is replayed with
the same partition scope as its original load (earlier batches only, the registry snapshot of its
day), so a replay and a rerun of the partition agree (spec §9a). A batch that is not a pipeline
partition (for example one loaded with `pactline check`) sees every other batch.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field

import duckdb

from pactline.contracts.models import Contract
from pactline.engine.replay import replay
from pactline.engine.runner import Engine, RunResult
from pactline.engine.scope import Scope, Snapshot
from pactline.engine.sql import qualified
from pactline.engine.warehouse import existing_tables
from pactline.logs import log_context
from pactline.pipelines.core import PartitionError, Pipeline
from pactline.pipelines.specs import SNAPSHOT_COLUMN, SOURCES
from pactline.store import alerts, incidents
from pactline.store import db as store_db
from pactline.store.db import session
from pactline.store.runs import mark_discarded, record

log = logging.getLogger(__name__)


@dataclass
class QuarantinedBatch:
    table: str
    batch_id: str
    open_rows: int
    replayed_rows: int
    rules: dict[str, int] = field(default_factory=dict)  # failed rule -> open rows


def quarantine_summary(con: duckdb.DuckDBPyConnection, table: str | None = None) -> list[QuarantinedBatch]:
    """Every quarantined batch with its open and replayed rows and the rules its open rows fail."""
    tables = sorted(existing_tables(con, "quarantine"))
    if table is not None:
        if table not in tables:
            raise PartitionError(f"no quarantine table {table!r}; known: {', '.join(tables) or 'none'}")
        tables = [table]
    out: list[QuarantinedBatch] = []
    for t in tables:
        rel = qualified("quarantine", t)
        batches = con.execute(
            f'SELECT "_batch_id", count(*) FILTER (WHERE "_replay_status" = \'open\'), '
            f"count(*) FILTER (WHERE \"_replay_status\" = 'replayed') FROM {rel} GROUP BY 1 ORDER BY 1"
        ).fetchall()
        rules: dict[str, dict[str, int]] = {}
        for batch, rule, n in con.execute(
            f'SELECT "_batch_id", r, count(*) FROM (SELECT "_batch_id", unnest("_failed_rules") AS r FROM {rel} '
            "WHERE \"_replay_status\" = 'open') GROUP BY 1, 2 ORDER BY 1, 3 DESC, 2"
        ).fetchall():
            rules.setdefault(str(batch), {})[str(rule)] = int(n)
        out += [QuarantinedBatch(t, str(b), int(o), int(r), rules.get(str(b), {})) for b, o, r in batches]
    return out


def open_rows_failing(con: duckdb.DuckDBPyConnection, table: str, rule: str) -> int:
    """Open quarantined rows of `table` (any batch) that fail `rule`."""
    if table not in existing_tables(con, "quarantine"):
        return 0
    row = con.execute(
        f"SELECT count(*) FROM {qualified('quarantine', table)} "
        'WHERE "_replay_status" = \'open\' AND list_contains("_failed_rules", $rule)',
        {"rule": rule},
    ).fetchone()
    return int(row[0]) if row else 0


def discard_batch(pipe: Pipeline, table: str, batch: str) -> int:
    """Mark a batch's open quarantined rows `discarded` (kept for audit, never replayed).
    Returns the number of rows discarded."""
    with pipe.connect() as con:
        if table not in existing_tables(con, "quarantine"):
            raise PartitionError(f"no quarantine table {table!r}")
        rel = qualified("quarantine", table)
        row = con.execute(
            f"UPDATE {rel} SET \"_replay_status\" = 'discarded' "
            'WHERE "_batch_id" = $b AND "_replay_status" = \'open\' RETURNING 1',
            {"b": batch},
        ).fetchall()
    with session(pipe.settings) as s:
        mark_discarded(s, table, batch)
    log.info("batch discarded", extra={"table": table, "partition": batch, "rows": len(row)})
    return len(row)


def replay_batches(
    pipe: Pipeline,
    table: str,
    batches: list[str] | None = None,
    contract: Contract | None = None,
    run_id: str | None = None,
) -> list[RunResult]:
    """Replay `batches` of `table` (default: every batch with open rows) against the current
    contract (`contract`, or the table's contract in the contracts folder). Each replay is
    recorded in the metadata store (kind `replay`); an incident whose rule no quarantined row of
    the table fails any more is resolved (`auto_resolved`)."""
    run_id = run_id or uuid.uuid4().hex
    store_db.ready_engine(pipe.settings)
    spec = SOURCES.get(table)
    if contract is None:
        if spec is None:
            raise PartitionError(f"{table!r} is not a pipeline table; pass its contract file")
        contract = pipe.contract(spec)
    results = []
    with log_context(run_id=run_id, source=table), pipe.connect() as con:
        if batches is None:
            batches = [b.batch_id for b in quarantine_summary(con, table) if b.open_rows]
        for batch in batches:
            key = spec.parse_batch(batch) if spec else None
            scope = Scope(others_only=True)
            if spec is not None and key is not None:
                snaps = {}
                if spec.fk_snapshot:
                    snaps[spec.fk_snapshot] = Snapshot(SNAPSHOT_COLUMN[spec.fk_snapshot], Pipeline.as_of(key))
                scope = Scope(prior_only=True, snapshots=snaps)
            with log_context(partition=batch):
                result = replay(Engine(con), contract, batch, object_name=table, run_id=run_id, scope=scope)
                with session(pipe.settings) as s:
                    run = record(s, result, "replay")
                    rules = [r.key for r in result.rule_results]
                    resolved = incidents.auto_resolve(
                        s, f"silver/{table}", rules, lambda rule: open_rows_failing(con, table, rule), run.id
                    )
                    if resolved:
                        log.info("incidents auto-resolved", extra={"incidents": [i.id for i in resolved]})
                alerts.notify(pipe.settings, run.id, run.opened)
                c = result.counts
                log.info(
                    "batch replayed",
                    extra={
                        "table": table,
                        "status": result.status,
                        "contract_version": contract.version,
                        "rows_in": c.rows_in,
                        "rows_replayed": c.rows_valid,
                        "rows_still_quarantined": c.rows_quarantined,
                        "rows_deduplicated": c.rows_deduplicated,
                    },
                )
            results.append(result)
    return results
