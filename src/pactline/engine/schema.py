"""Phase 1: compare a batch's columns with the contract (spec §3, FR-05)."""

from __future__ import annotations

from dataclasses import dataclass

import duckdb

from pactline.contracts.models import SchemaObject
from pactline.contracts.types import duckdb_type_to_canonical, is_compatible, resolve


@dataclass(frozen=True)
class SchemaFinding:
    key: str
    kind: str  # missing_required | missing_optional | type_mismatch | drift_extra
    column: str
    blocking: bool
    detail: str


def describe(con: duckdb.DuckDBPyConnection, relation_sql: str) -> dict[str, str]:
    """Column name (lower case) -> DuckDB type of a relation."""
    rows = con.execute(f"DESCRIBE SELECT * FROM {relation_sql}").fetchall()
    return {str(r[0]).lower(): str(r[1]) for r in rows}


def check_schema(source: dict[str, str], obj: SchemaObject) -> list[SchemaFinding]:
    """`source` is the DESCRIBE result. Audit columns (leading underscore) are ignored."""
    findings: list[SchemaFinding] = []
    o = obj.name
    for p in obj.properties:
        expected = resolve(p.physical_type, p.logical_type)
        if p.name not in source:
            kind = "missing_required" if p.required else "missing_optional"
            findings.append(
                SchemaFinding(
                    f"{o}.{p.name}:schema.{kind}", kind, p.name, p.required, f"column {p.name!r} is missing"
                )
            )
            continue
        actual = duckdb_type_to_canonical(source[p.name])
        if actual is None or not is_compatible(actual, expected):
            findings.append(
                SchemaFinding(
                    f"{o}.{p.name}:schema.type_mismatch",
                    "type_mismatch",
                    p.name,
                    True,
                    f"column {p.name!r} is {source[p.name]}, contract expects {expected}",
                )
            )
    declared = set(obj.column_names)
    for name, dtype in source.items():
        if name not in declared and not name.startswith("_"):
            findings.append(
                SchemaFinding(
                    f"{o}.{name}:schema.drift_extra",
                    "drift_extra",
                    name,
                    False,
                    f"column {name!r} ({dtype}) is not in the contract; kept in bronze only",
                )
            )
    return findings
