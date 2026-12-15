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
from pactline.monitoring import runlog
from pactline.pipelines.core import PartitionError, Pipeline
from pactline.pipelines.specs import SNAPSHOT_COLUMN, SOURCES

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


def replay_batches(
    pipe: Pipeline,
    table: str,
    batches: list[str] | None = None,
    contract: Contract | None = None,
    run_id: str | None = None,
) -> list[RunResult]:
    """Replay `batches` of `table` (default: every batch with open rows) against the current
    contract (`contract`, or the table's contract in the contracts folder). Each replay is
    recorded in `ops` (kind `replay`)."""
    run_id = run_id or uuid.uuid4().hex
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
                runlog.record(con, result, "replay")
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
