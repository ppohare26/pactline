"""Builders for small contracts and batches used by the engine tests."""

from __future__ import annotations

import copy
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

import duckdb

from pactline.contracts.loader import ContractError, known_objects, validate_document
from pactline.contracts.models import Contract
from pactline.engine.runner import Engine, RunResult

T0 = datetime(2026, 1, 1)


def prop(name: str, ptype: str = "DOUBLE", **extra: Any) -> dict[str, Any]:
    logical = {
        "DOUBLE": "number",
        "INTEGER": "integer",
        "BIGINT": "integer",
        "VARCHAR": "string",
        "TIMESTAMP": "timestamp",
        "DATE": "date",
        "BOOLEAN": "boolean",
    }[ptype]
    return {"name": name, "logicalType": logical, "physicalType": ptype, **extra}


def contract_doc(
    properties: list[dict[str, Any]],
    quality: list[dict[str, Any]] | None = None,
    name: str = "t",
    version: str = "1.0.0",
    custom: list[dict[str, Any]] | None = None,
    sla: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    obj: dict[str, Any] = {
        "name": name,
        "logicalType": "object",
        "physicalType": "table",
        "properties": properties,
    }
    if quality:
        obj["quality"] = quality
    doc: dict[str, Any] = {
        "apiVersion": "v3.2.0",
        "kind": "DataContract",
        "id": f"test-{name}",
        "version": version,
        "status": "active",
        "schema": [obj],
    }
    if custom:
        doc["customProperties"] = custom
    if sla:
        doc["slaProperties"] = sla
    return doc


def make_contract(doc: dict[str, Any], others: Sequence[dict[str, Any]] = ()) -> Contract:
    report = validate_document(copy.deepcopy(doc), "test", known_objects([doc, *others]))
    if report.contract is None:
        raise ContractError("test", report.problems)
    return report.contract


def seq_rule(rule_id: str, severity: str = "error", **impl: Any) -> dict[str, Any]:
    return {
        "id": rule_id,
        "type": "custom",
        "engine": "pactline",
        "severity": severity,
        "implementation": impl,
    }


def load_table(
    con: duckdb.DuckDBPyConnection, name: str, columns: dict[str, str], rows: Sequence[Sequence[Any]]
) -> str:
    con.execute(f"CREATE OR REPLACE TABLE {name} ({', '.join(f'{c} {t}' for c, t in columns.items())})")
    if rows:
        placeholders = ", ".join("?" for _ in columns)
        con.executemany(f"INSERT INTO {name} VALUES ({placeholders})", [list(r) for r in rows])
    return name


def run(
    con: duckdb.DuckDBPyConnection,
    contract: Contract,
    columns: dict[str, str],
    rows: Sequence[Sequence[Any]],
    **kwargs: Any,
) -> RunResult:
    load_table(con, "batch_in", columns, rows)
    return Engine(con).run(contract, "batch_in", **kwargs)


def failed_rules(con: duckdb.DuckDBPyConnection, table: str, key_col: str) -> dict[Any, list[str]]:
    """key value -> sorted _failed_rules for every quarantined row."""
    rows = con.execute(f'SELECT {key_col}, "_failed_rules" FROM quarantine.{table}').fetchall()
    return {r[0]: sorted(r[1]) for r in rows}


def silver_keys(con: duckdb.DuckDBPyConnection, table: str, key_col: str) -> list[Any]:
    return sorted(r[0] for r in con.execute(f"SELECT {key_col} FROM silver.{table}").fetchall())


def hours(n: int) -> datetime:
    return T0 + timedelta(hours=n)
