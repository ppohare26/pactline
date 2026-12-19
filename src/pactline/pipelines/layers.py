"""Bronze and silver loads for one partition (architecture §3.1, §4).

* **Bronze** keeps what the source sent, with audit columns `_batch_id`, `_source_file`,
  `_ingested_at` and `_row_hash`. Its table grows additively when a source adds a column. A
  partition load replaces that partition's earlier load in one transaction, so a rerun never
  duplicates bronze rows.
* **Silver** (and quarantine) is written only by the contract engine, as a partitioned run: the
  batch sees only earlier batches and replaces its own rows atomically (`engine.scope`).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

import duckdb

from pactline.contracts.models import Contract
from pactline.engine.runner import Engine, RunResult
from pactline.engine.scope import Scope, Snapshot
from pactline.engine.sql import q, qualified
from pactline.pipelines.specs import SNAPSHOT_COLUMN, SourceSpec
from pactline.sources.landing import Landing

log = logging.getLogger(__name__)
BRONZE_AUDIT = ("_batch_id", "_source_file", "_ingested_at", "_row_hash")
# Which columns each bronze batch actually delivered. Bronze is the union of every batch's columns, so
# without this a column a batch dropped (DQ-05) would look like a column it sent as NULL.
DELIVERY = "_pl_delivery"


class LoadError(RuntimeError):
    pass


class SchemaChangeError(LoadError):
    """The source changed a column's type (DQ-19). Bronze cannot hold both types in one column, so
    the batch is blocked before bronze and nothing is written."""

    def __init__(self, table: str, column: str, was: str, now: str) -> None:
        self.table, self.column, self.was, self.now = table, column, was, now
        super().__init__(f"bronze.{table}.{column} is {was} but the source now sends {now}")


@dataclass(frozen=True)
class BronzeResult:
    batch_id: str
    files: tuple[str, ...]
    rows: int


def _columns(con: duckdb.DuckDBPyConnection, schema: str, table: str) -> dict[str, str]:
    rows = con.execute(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_schema = $s AND table_name = $t AND table_catalog = current_database() "
        "ORDER BY ordinal_position",
        {"s": schema, "t": table},
    ).fetchall()
    return {str(r[0]): str(r[1]) for r in rows}


def _describe(con: duckdb.DuckDBPyConnection, relation: str) -> dict[str, str]:
    return {str(r[0]): str(r[1]) for r in con.execute(f"DESCRIBE {relation}").fetchall()}


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _evolve_bronze(con: duckdb.DuckDBPyConnection, table: str, staged: str) -> None:
    con.execute("CREATE SCHEMA IF NOT EXISTS bronze")
    incoming = _describe(con, q(staged))
    current = _columns(con, "bronze", table)
    if not current:
        cols = ", ".join(f"{q(n)} {t}" for n, t in incoming.items())
        audit = '"_batch_id" VARCHAR, "_source_file" VARCHAR, "_ingested_at" TIMESTAMP, "_row_hash" VARCHAR'
        con.execute(f"CREATE TABLE {qualified('bronze', table)} ({cols}, {audit})")
        return
    for name, dtype in incoming.items():
        if name not in current:
            log.info("bronze schema drift: new column", extra={"table": table, "column": name})
            con.execute(f"ALTER TABLE {qualified('bronze', table)} ADD COLUMN {q(name)} {dtype}")
        elif current[name] != dtype:
            raise SchemaChangeError(table, name, current[name], dtype)


def load_bronze(
    con: duckdb.DuckDBPyConnection,
    spec: SourceSpec,
    batch_id: str,
    landing: Landing,
    rels: Sequence[str],
    json_rows: Sequence[tuple[Any, ...]] | None = None,
    json_columns: Sequence[tuple[str, str]] | None = None,
) -> BronzeResult:
    """Replace partition `batch_id` of `bronze.<spec.name>` with the rows of the landing files."""
    staged = f"_pl_land_{spec.name}"
    con.execute(f"DROP TABLE IF EXISTS {q(staged)}")
    if spec.file_format == "parquet":
        with landing.local_copies(list(rels)) as paths:
            if not paths:
                raise LoadError(f"no landing files for {spec.name} {batch_id}")
            parts = [
                f'SELECT *, {_literal(rel)} AS "_source_file" FROM read_parquet({_literal(path)})'
                for rel, path in zip(rels, paths, strict=True)
            ]
            con.execute(f"CREATE TEMP TABLE {q(staged)} AS " + " UNION ALL BY NAME ".join(parts))
    else:
        if json_rows is None or json_columns is None or len(rels) != 1:
            raise LoadError("JSON sources are parsed by their client and passed as rows")
        ddl = ", ".join(f"{q(n)} {t}" for n, t in json_columns)
        con.execute(f'CREATE TEMP TABLE {q(staged)} ({ddl}, "_source_file" VARCHAR)')
        if json_rows:
            marks = ", ".join("?" for _ in range(len(json_columns) + 1))
            con.executemany(f"INSERT INTO {q(staged)} VALUES ({marks})", [(*r, rels[0]) for r in json_rows])
    source_cols = [c for c in _describe(con, q(staged)) if c != "_source_file"]
    con.execute(
        f"CREATE OR REPLACE TEMP TABLE {q(staged + '_data')} AS "
        f'SELECT * EXCLUDE ("_source_file") FROM {q(staged)} LIMIT 0'
    )
    try:
        _ensure_delivery(con)
        now = datetime.now(UTC).replace(tzinfo=None)
        try:
            _evolve_bronze(con, spec.name, staged + "_data")
        except SchemaChangeError as exc:
            # Nothing reaches bronze; the delivery record remembers why, so the silver step (a
            # separate Dagster step) reports the block instead of re-reading the earlier delivery.
            blocked = json.dumps({"column": exc.column, "was": exc.was, "now": exc.now})
            with _transaction(con):
                _record_delivery(con, spec.name, batch_id, source_cols, now, blocked)
            raise
        payload = ", ".join(f"{q(c)} := {q(c)}" for c in sorted(source_cols))
        with _transaction(con):
            con.execute(
                f'DELETE FROM {qualified("bronze", spec.name)} WHERE "_batch_id" = $b', {"b": batch_id}
            )
            con.execute(
                f'INSERT INTO {qualified("bronze", spec.name)} BY NAME SELECT *, $b AS "_batch_id", '
                f'$now AS "_ingested_at", sha256(to_json(struct_pack({payload}))) AS "_row_hash" '
                f"FROM {q(staged)}",
                {"b": batch_id, "now": now},
            )
            _record_delivery(con, spec.name, batch_id, source_cols, now)
        row = con.execute(
            f'SELECT count(*) FROM {qualified("bronze", spec.name)} WHERE "_batch_id" = $b', {"b": batch_id}
        ).fetchone()
    finally:
        con.execute(f"DROP TABLE IF EXISTS {q(staged)}")
        con.execute(f"DROP TABLE IF EXISTS {q(staged + '_data')}")
    rows = int(row[0]) if row else 0
    log.info("bronze loaded", extra={"table": spec.name, "batch_id": batch_id, "rows": rows})
    return BronzeResult(batch_id, tuple(rels), rows)


@dataclass(frozen=True)
class Delivery:
    """What the latest delivery of a batch held: its columns, and a type change that blocked it."""

    columns: frozenset[str]
    blocked: SchemaChangeError | None


@contextmanager
def _transaction(con: duckdb.DuckDBPyConnection) -> Iterator[None]:
    con.begin()
    try:
        yield
        con.commit()
    except BaseException:
        con.rollback()
        raise


def _ensure_delivery(con: duckdb.DuckDBPyConnection) -> None:
    con.execute("CREATE SCHEMA IF NOT EXISTS bronze")
    con.execute(
        f"CREATE TABLE IF NOT EXISTS {qualified('bronze', DELIVERY)} ("
        '"table_name" VARCHAR, "_batch_id" VARCHAR, "columns" VARCHAR[], "blocked" VARCHAR, '
        '"_ingested_at" TIMESTAMP)'
    )


def _record_delivery(
    con: duckdb.DuckDBPyConnection,
    table: str,
    batch_id: str,
    columns: Sequence[str],
    now: datetime,
    blocked: str | None = None,
) -> None:
    con.execute(
        f'DELETE FROM {qualified("bronze", DELIVERY)} WHERE "table_name" = $t AND "_batch_id" = $b',
        {"t": table, "b": batch_id},
    )
    con.execute(
        f"INSERT INTO {qualified('bronze', DELIVERY)} BY NAME SELECT $t AS table_name, $b AS _batch_id, "
        "$c AS columns, $x AS blocked, $now AS _ingested_at",
        {"t": table, "b": batch_id, "c": sorted(columns), "x": blocked, "now": now},
    )


def delivery(con: duckdb.DuckDBPyConnection, table: str, batch_id: str) -> Delivery | None:
    """The latest delivery of `batch_id`, or None when it has not reached bronze (or bronze
    predates the delivery record)."""
    if not _columns(con, "bronze", DELIVERY):
        return None
    row = con.execute(
        f'SELECT "columns", "blocked" FROM {qualified("bronze", DELIVERY)} '
        'WHERE "table_name" = $t AND "_batch_id" = $b',
        {"t": table, "b": batch_id},
    ).fetchone()
    if row is None:
        return None
    blocked = None
    if row[1]:
        info = json.loads(row[1])
        blocked = SchemaChangeError(table, info["column"], info["was"], info["now"])
    return Delivery(frozenset(row[0]), blocked)


def load_silver(
    con: duckdb.DuckDBPyConnection,
    contract: Contract,
    spec: SourceSpec,
    batch_id: str,
    as_of: date,
    run_id: str,
) -> RunResult:
    """Run the contract engine on bronze partition `batch_id`, replacing its silver/quarantine rows."""
    bronze = _columns(con, "bronze", spec.name)
    if not bronze:
        raise LoadError(f"bronze.{spec.name} does not exist; load bronze first")
    obj = contract.object(spec.name)
    contract_cols = set(obj.column_names)
    latest = delivery(con, spec.name, batch_id)
    if latest is not None and latest.blocked is not None:
        raise latest.blocked
    sent = latest.columns if latest is not None else None
    # A contract column this batch did not send stays out of the view, so the schema check sees it
    # as missing (DQ-05) instead of the engine seeing NULLs.
    keep = [c for c in bronze if c not in BRONZE_AUDIT and c in contract_cols and (sent is None or c in sent)]
    extras = [c for c in bronze if c not in BRONZE_AUDIT and c not in contract_cols]
    if extras and sent is not None:
        keep += [c for c in extras if c in sent]
    elif extras:
        # A drifted column that this batch did not send is not drift for this batch.
        present = con.execute(
            f"SELECT {', '.join(f'count({q(c)})' for c in extras)} FROM {qualified('bronze', spec.name)} "
            'WHERE "_batch_id" = $b',
            {"b": batch_id},
        ).fetchone()
        keep += [c for c, n in zip(extras, present or (), strict=True) if n]
    view = f"_pl_in_{spec.name}"
    con.execute(
        f"CREATE OR REPLACE TEMP VIEW {q(view)} AS SELECT {', '.join(q(c) for c in keep)} "
        f'FROM {qualified("bronze", spec.name)} WHERE "_batch_id" = {_literal(batch_id)}'
    )
    snapshots = {}
    if spec.fk_snapshot:
        snapshots[spec.fk_snapshot] = Snapshot(SNAPSHOT_COLUMN[spec.fk_snapshot], as_of)
    try:
        result = Engine(con).run(
            contract,
            view,
            object_name=spec.name,
            batch_id=batch_id,
            run_id=run_id,
            scope=Scope(prior_only=True, snapshots=snapshots),
        )
    finally:
        con.execute(f"DROP VIEW IF EXISTS {q(view)}")
    c = result.counts
    log.info(
        "silver loaded",
        extra={
            "table": spec.name,
            "batch_id": batch_id,
            "status": result.status,
            "rows_in": c.rows_in,
            "rows_valid": c.rows_valid,
            "rows_quarantined": c.rows_quarantined,
            "rows_deduplicated": c.rows_deduplicated,
            "rows_warned": c.rows_warned,
        },
    )
    return result
