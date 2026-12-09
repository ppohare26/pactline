"""Physical and logical type rules shared by lint, schema checks and the breaking-change diff.

Widening order (rule compilation spec §3): a value of a narrower type can always be stored in a
wider one, never the reverse.
"""

from __future__ import annotations

import re

# Canonical DuckDB physical types Pactline can enforce, with the aliases accepted in contracts.
_ALIASES: dict[str, str] = {
    "TINYINT": "TINYINT",
    "INT1": "TINYINT",
    "SMALLINT": "SMALLINT",
    "INT2": "SMALLINT",
    "INTEGER": "INTEGER",
    "INT": "INTEGER",
    "INT4": "INTEGER",
    "BIGINT": "BIGINT",
    "INT8": "BIGINT",
    "LONG": "BIGINT",
    "FLOAT": "FLOAT",
    "REAL": "FLOAT",
    "FLOAT4": "FLOAT",
    "DOUBLE": "DOUBLE",
    "FLOAT8": "DOUBLE",
    "VARCHAR": "VARCHAR",
    "STRING": "VARCHAR",
    "TEXT": "VARCHAR",
    "BOOLEAN": "BOOLEAN",
    "BOOL": "BOOLEAN",
    "DATE": "DATE",
    "TIMESTAMP": "TIMESTAMP",
    "DATETIME": "TIMESTAMP",
    "TIMESTAMP_S": "TIMESTAMP",
    "TIMESTAMP_MS": "TIMESTAMP",
    "TIMESTAMP_NS": "TIMESTAMP",
}

_LOGICAL_DEFAULT: dict[str, str] = {
    "string": "VARCHAR",
    "integer": "BIGINT",
    "number": "DOUBLE",
    "boolean": "BOOLEAN",
    "date": "DATE",
    "timestamp": "TIMESTAMP",
}

# Each chain lists types from narrowest to widest. Two types are compatible (source -> target)
# when both are in one chain and the source is not after the target.
_CHAINS: tuple[tuple[str, ...], ...] = (
    ("TINYINT", "SMALLINT", "INTEGER", "BIGINT", "DOUBLE"),
    ("FLOAT", "DOUBLE"),
    ("DATE", "TIMESTAMP"),
    ("VARCHAR",),
    ("BOOLEAN",),
)

_LOGICAL_ORDER = {"integer": 0, "number": 1}

_PARAMS = re.compile(r"\s*\(.*\)\s*$")


class UnsupportedTypeError(ValueError):
    pass


def canonical(physical_type: str) -> str:
    """Normalise a physical type name (`varchar(10)` -> `VARCHAR`). Raises on unknown types."""
    base = _PARAMS.sub("", physical_type.strip()).upper()
    if base in _ALIASES:
        return _ALIASES[base]
    raise UnsupportedTypeError(f"unsupported physical type {physical_type!r}")


def resolve(physical_type: str | None, logical_type: str | None) -> str:
    """The DuckDB type Pactline stores a column as."""
    if physical_type:
        return canonical(physical_type)
    if logical_type in _LOGICAL_DEFAULT:
        return _LOGICAL_DEFAULT[logical_type]
    raise UnsupportedTypeError(f"cannot derive a physical type from logicalType {logical_type!r}")


def is_compatible(source: str, target: str) -> bool:
    """True when values of `source` type can be stored as `target` without loss of meaning."""
    if source == target:
        return True
    for chain in _CHAINS:
        if source in chain and target in chain:
            return chain.index(source) <= chain.index(target)
    return False


def duckdb_type_to_canonical(duckdb_type: str) -> str | None:
    """Map a type reported by DuckDB's DESCRIBE to a canonical name, or None if unsupported."""
    t = duckdb_type.upper()
    if t.startswith("DECIMAL"):
        return "DOUBLE"
    if t.startswith("TIMESTAMP WITH TIME ZONE"):
        return None
    try:
        return canonical(t)
    except UnsupportedTypeError:
        return None


def is_widening_logical(old: str | None, new: str | None) -> bool | None:
    """True for integer -> number, False for number -> integer, None if not comparable."""
    if old in _LOGICAL_ORDER and new in _LOGICAL_ORDER:
        return _LOGICAL_ORDER[old] <= _LOGICAL_ORDER[new]
    return None
