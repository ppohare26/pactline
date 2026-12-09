"""Warehouse layout for the engine's outputs (data model §1): silver and quarantine tables."""

from __future__ import annotations

import duckdb

from pactline.contracts.models import SchemaObject
from pactline.contracts.types import canonical, resolve
from pactline.engine.sql import q, qualified

LAYERS = ("bronze", "silver", "quarantine")

SILVER_AUDIT = (
    ("_batch_id", "VARCHAR"),
    ("_run_id", "VARCHAR"),
    ("_row_hash", "VARCHAR"),
    ("_warned_rules", "VARCHAR[]"),
)
QUARANTINE_AUDIT = (
    ("_batch_id", "VARCHAR"),
    ("_run_id", "VARCHAR"),
    ("_row_hash", "VARCHAR"),
    ("_failed_rules", "VARCHAR[]"),
    ("_warned_rules", "VARCHAR[]"),
    ("_quarantined_at", "TIMESTAMP"),
    ("_replay_status", "VARCHAR"),
    ("_replay_run_id", "VARCHAR"),
)


class WarehouseError(RuntimeError):
    pass


def contract_columns(obj: SchemaObject) -> list[tuple[str, str]]:
    return [(p.name, resolve(p.physical_type, p.logical_type)) for p in obj.properties]


def existing_tables(con: duckdb.DuckDBPyConnection, schema: str) -> set[str]:
    rows = con.execute(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = $s AND table_catalog = current_database()",
        {"s": schema},
    ).fetchall()
    return {str(r[0]) for r in rows}


def _columns(con: duckdb.DuckDBPyConnection, schema: str, table: str) -> dict[str, str]:
    rows = con.execute(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_schema = $s AND table_name = $t AND table_catalog = current_database()",
        {"s": schema, "t": table},
    ).fetchall()
    return {str(r[0]): str(r[1]) for r in rows}


def _ensure_table(
    con: duckdb.DuckDBPyConnection, schema: str, table: str, columns: list[tuple[str, str]]
) -> None:
    current = _columns(con, schema, table)
    if not current:
        ddl = ", ".join(f"{q(n)} {t}" for n, t in columns)
        con.execute(f"CREATE TABLE IF NOT EXISTS {qualified(schema, table)} ({ddl})")
        return
    for name, dtype in columns:
        if name not in current:
            # Additive evolution only (a new optional column). Anything else needs a migration.
            con.execute(f"ALTER TABLE {qualified(schema, table)} ADD COLUMN {q(name)} {dtype}")
        elif not name.startswith("_") and canonical_or_raw(current[name]) != dtype:
            raise WarehouseError(
                f"{schema}.{table}.{name} is {current[name]} but the contract now says {dtype}; "
                "a type change needs a data migration"
            )


def canonical_or_raw(dtype: str) -> str:
    try:
        return canonical(dtype)
    except ValueError:
        return dtype


def ensure_layers(con: duckdb.DuckDBPyConnection, obj: SchemaObject) -> None:
    for layer in LAYERS:
        con.execute(f"CREATE SCHEMA IF NOT EXISTS {q(layer)}")
    cols = contract_columns(obj)
    _ensure_table(con, "silver", obj.name, cols + list(SILVER_AUDIT))
    _ensure_table(con, "quarantine", obj.name, cols + list(QUARANTINE_AUDIT))
