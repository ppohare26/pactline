"""Which published rows a run may see, and whether it replaces its own batch (spec §9a).

Pipelines load time partitions. For a rerun or a backfill to give exactly the result of the
original incremental run (FR-11, FR-13, DQ-01, DQ-02), a partition must be evaluated against the
same context it originally saw. With `Scope(prior_only=True)`:

* every read of the object's own silver/quarantine rows (dedup, unique, primary-key conflicts,
  carry-in rows for sequence rules, the event-time watermark, the duplicateValues metric) sees only
  rows from batches whose id sorts **before** this batch. Batch ids must therefore sort in time
  order (for example `GW-20260101T10`);
* routing deletes the batch's previous rows from silver and quarantine in the same transaction
  that inserts the new ones, so a rerun replaces the partition atomically.

`snapshots` restricts a relationship target to its latest snapshot as of a date, so a foreign key
to the asset registry checks the registry as it was when the batch arrived (DQ-11).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date

from pactline.engine.sql import q, qualified

_BATCH_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


class ScopeError(ValueError):
    pass


@dataclass(frozen=True)
class Snapshot:
    column: str
    as_of: date


@dataclass(frozen=True)
class Scope:
    """`prior_only`: a time partition sees only batches that sort before it. `others_only`: a batch
    that is not a time partition (for example one checked with `pactline check`) sees every batch
    but itself; replay uses it so a batch's own rows never count as its context (spec §8)."""

    prior_only: bool = False
    snapshots: Mapping[str, Snapshot] = field(default_factory=dict)
    others_only: bool = False


def _literal(batch_id: str) -> str:
    if not _BATCH_ID.match(batch_id):
        raise ScopeError(f"batch id {batch_id!r} must match {_BATCH_ID.pattern} in a partitioned run")
    return f"'{batch_id}'"


def own_rows(layer: str, table: str, batch_id: str, scope: Scope) -> str:
    """SQL relation for the object's own published rows in `layer`, as this run may see them."""
    rel = qualified(layer, table)
    if scope.prior_only:
        return f'(SELECT * FROM {rel} WHERE "_batch_id" < {_literal(batch_id)})'
    if scope.others_only:
        return f'(SELECT * FROM {rel} WHERE "_batch_id" <> {_literal(batch_id)})'
    return rel


def target_rows(table: str, scope: Scope) -> str:
    """SQL relation for a relationship target in silver (latest snapshot when configured)."""
    rel = qualified("silver", table)
    snap = scope.snapshots.get(table)
    if snap is None:
        return rel
    col, day = q(snap.column), snap.as_of.isoformat()
    return f"(SELECT * FROM {rel} WHERE {col} = (SELECT max({col}) FROM {rel} WHERE {col} <= DATE '{day}'))"


def replace_sql(layer: str, table: str, batch_id: str) -> str:
    return f'DELETE FROM {qualified(layer, table)} WHERE "_batch_id" = {_literal(batch_id)}'
