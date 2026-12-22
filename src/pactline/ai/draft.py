"""Draft a contract from profiled data (FR-04). Drafts are never activated automatically.

`profile` reads a Parquet, CSV or JSON file with DuckDB in one pass per column type and
`draft_contract` turns the profile into an ODCS v3.2.0 document with `status: draft`:

* types from DuckDB's types; `required` when the sample has no null;
* numeric ranges (`logicalTypeOptions` minimum/maximum) widened by a margin of the observed span;
* `enum` for low-cardinality text, `maxLength` otherwise; `unique` when every value is distinct;
* `varyingByDesign` for every floating-point column: false when it is constant in the sample
  (at most `CONSTANT_DISTINCT` distinct values, or a relative spread under `CONSTANT_CV`), true
  otherwise. Stage 3 profiling found this split on C-MAPSS FD001 (T-DRAFT-002).

Every property says what was measured, so a reviewer sees why it was proposed. The registry
refuses `status: draft` (`store.registry.publish`): a person must review and set the status.
`describe_columns` optionally asks the local model for column descriptions from the profile
(names, types and aggregate statistics; never rows).
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from pactline.ai.summary import ModelError
from pactline.contracts.types import duckdb_type_to_canonical

CONSTANT_DISTINCT = 2
CONSTANT_CV = 1e-5
ENUM_MAX = 12
ENUM_MIN_ROWS_PER_VALUE = 20
LOGICAL = {"TINYINT": "integer", "SMALLINT": "integer", "INTEGER": "integer", "BIGINT": "integer",
           "FLOAT": "number", "DOUBLE": "number", "VARCHAR": "string", "BOOLEAN": "boolean", "DATE": "date",
           "TIMESTAMP": "timestamp"}  # fmt: skip
READERS = {".parquet": "read_parquet", ".csv": "read_csv_auto", ".txt": "read_csv_auto", ".json": "read_json_auto",
           ".jsonl": "read_json_auto", ".ndjson": "read_json_auto"}  # fmt: skip


class DraftError(ValueError):
    pass


@dataclass(frozen=True)
class ColumnProfile:
    name: str
    duck_type: str
    physical: str | None  # canonical Pactline type, None when unsupported
    rows: int
    nulls: int
    distinct: int
    minimum: Any = None
    maximum: Any = None
    mean: float | None = None
    std: float | None = None
    max_length: int | None = None
    values: tuple[str, ...] | None = None  # every distinct value, for low-cardinality text

    @property
    def null_rate(self) -> float:
        return self.nulls / self.rows if self.rows else 0.0

    @property
    def is_float(self) -> bool:
        return self.physical in ("DOUBLE", "FLOAT")

    @property
    def constant(self) -> bool:
        if self.distinct <= CONSTANT_DISTINCT:
            return True
        if self.mean is None or self.std is None:
            return False
        return self.std <= CONSTANT_CV * max(abs(self.mean), 1e-12)


def _reader(path: Path) -> str:
    fn = READERS.get(path.suffix.lower())
    if fn is None:
        raise DraftError(f"{path.name}: use a .parquet, .csv or .json file")
    if not path.is_file():
        raise DraftError(f"{path} does not exist")
    return fn


def profile(path: Path, con: duckdb.DuckDBPyConnection | None = None) -> list[ColumnProfile]:
    con = con or duckdb.connect()
    literal = "'" + str(path).replace("'", "''") + "'"  # a view cannot take a bound parameter
    con.execute(f"CREATE OR REPLACE TEMP VIEW _draft AS SELECT * FROM {_reader(path)}({literal})")
    cols = con.execute("SELECT column_name, column_type FROM (DESCRIBE _draft)").fetchall()
    total_row = con.execute("SELECT count(*) FROM _draft").fetchone()
    total = int(total_row[0]) if total_row else 0
    out = []
    for name, duck_type in cols:
        qn = '"' + str(name).replace('"', '""') + '"'
        physical = duckdb_type_to_canonical(str(duck_type))
        numeric = physical in ("TINYINT", "SMALLINT", "INTEGER", "BIGINT", "FLOAT", "DOUBLE")
        stats = (
            f"count({qn}), count(DISTINCT {qn}), min({qn}), max({qn}), "
            + (f"avg({qn}), stddev_pop({qn}), " if numeric else "NULL, NULL, ")
            + (f"max(length({qn}))" if physical == "VARCHAR" else "NULL")
        )
        row = con.execute(f"SELECT {stats} FROM _draft").fetchone()
        if row is None:  # pragma: no cover - an aggregate always returns one row
            raise DraftError(f"could not profile {name}")
        non_null, distinct, lo, hi, mean, std, max_len = row
        values = None
        if physical == "VARCHAR" and 0 < distinct <= ENUM_MAX:
            found = con.execute(
                f"SELECT DISTINCT {qn} FROM _draft WHERE {qn} IS NOT NULL ORDER BY 1"
            ).fetchall()
            values = tuple(str(v[0]) for v in found)
        out.append(
            ColumnProfile(
                str(name), str(duck_type), physical, total, total - int(non_null), int(distinct), lo, hi,
                float(mean) if mean is not None else None, float(std) if std is not None else None,
                int(max_len) if max_len is not None else None, values,
            )
        )  # fmt: skip
    return out


def _round(value: float, up: bool) -> float:
    if value == 0 or not math.isfinite(value):
        return value
    digits = max(0, 4 - math.floor(math.log10(abs(value))))
    scale = 10**digits
    rounded = math.ceil(value * scale) if up else math.floor(value * scale)
    return float(rounded / scale)


def _range(p: ColumnProfile, margin: float) -> dict[str, Any]:
    lo, hi = p.minimum, p.maximum
    if lo is None or hi is None:
        return {}
    span = float(hi) - float(lo)
    pad = span * margin if span else max(abs(float(hi)) * margin, 1.0) if p.is_float else 0.0
    if p.physical in ("DOUBLE", "FLOAT"):
        return {"minimum": _round(float(lo) - pad, up=False), "maximum": _round(float(hi) + pad, up=True)}
    return {"minimum": math.floor(float(lo) - pad), "maximum": math.ceil(float(hi) + pad)}


def _describe(p: ColumnProfile) -> str:
    parts = [f"{p.null_rate:.1%} null", f"{p.distinct} distinct"]
    if p.minimum is not None and p.physical not in ("VARCHAR", "BOOLEAN"):
        parts.append(f"min {p.minimum}, max {p.maximum}")
    if p.is_float:
        parts.append("constant in the sample" if p.constant else "varies in the sample")
    return f"Profiled over {p.rows} rows: " + ", ".join(parts) + "."


def _property(p: ColumnProfile, margin: float) -> dict[str, Any]:
    if p.physical is None:
        raise DraftError(f"column {p.name!r} has type {p.duck_type}, which Pactline cannot enforce")
    prop: dict[str, Any] = {"name": p.name, "logicalType": LOGICAL[p.physical], "physicalType": p.physical,
                            "required": p.nulls == 0 and p.rows > 0, "description": _describe(p)}  # fmt: skip
    if p.rows and p.distinct == p.rows - p.nulls and p.nulls == 0 and p.rows > 1:
        prop["unique"] = True
    options: dict[str, Any] = {}
    if p.physical in ("TINYINT", "SMALLINT", "INTEGER", "BIGINT", "FLOAT", "DOUBLE"):
        options = _range(p, margin)
    elif p.physical == "VARCHAR":
        many_rows = p.rows - p.nulls >= ENUM_MIN_ROWS_PER_VALUE * max(p.distinct, 1)
        if p.values and many_rows and not prop.get("unique"):
            prop["enum"] = [{"value": v} for v in p.values]
        elif p.max_length:
            options = {"maxLength": p.max_length}
    if options:
        prop["logicalTypeOptions"] = options
    if p.is_float:
        prop["customProperties"] = [{"property": "varyingByDesign", "value": not p.constant}]
    return prop


def draft_contract(
    profiles: list[ColumnProfile],
    object_name: str,
    source: str,
    margin: float = 0.1,
    now: datetime | None = None,
) -> dict[str, Any]:
    if not profiles:
        raise DraftError("the file has no columns")
    now = now or datetime.now(UTC)
    rows = profiles[0].rows
    return {
        "apiVersion": "v3.2.0",
        "kind": "DataContract",
        "id": f"draft-{object_name.replace('_', '-')}",
        "name": f"{object_name} (draft)",
        "version": "0.1.0",
        "status": "draft",
        "contractCreatedTs": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "description": {
            "purpose": f"Draft generated by `pactline draft` from {source} ({rows} rows). Review every "
            "property, then set an owner, a version and the status before publishing.",
            "limitations": "Types, required flags, ranges, enums and varying channels reflect one sample only. "
            "Nothing here is enforced until a person activates it.",
        },
        "schema": [{
            "name": object_name, "physicalName": object_name, "physicalType": "table", "logicalType": "object",
            "description": f"Profiled from {source}.", "properties": [_property(p, margin) for p in profiles],
        }],
    }  # fmt: skip


class ColumnText(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    description: str = Field(min_length=1, max_length=240)


class Descriptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    columns: list[ColumnText]


DESCRIBE_PROMPT = """You write one-sentence column descriptions for a data contract draft.
You get each column's name, type and profile statistics (never data rows). Describe what the column
probably holds, from its name; do not repeat the statistics and do not invent units you cannot
infer. Reply with JSON only: {"columns": [{"name": ..., "description": ...}]}."""

Chat = Callable[[list[dict[str, str]], dict[str, Any]], str]


def describe_columns(doc: dict[str, Any], chat: Chat) -> int:
    """Prefix each property's description with a model suggestion. Returns how many were added;
    names the model invents are ignored. Raises ModelError when the model cannot be used."""
    props = {p["name"]: p for p in doc["schema"][0]["properties"]}
    lines = [f"{p['name']} ({p['physicalType']}): {p['description']}" for p in props.values()]
    messages = [{"role": "system", "content": DESCRIBE_PROMPT}, {"role": "user", "content": "\n".join(lines)}]
    reply = chat(messages, Descriptions.model_json_schema())
    try:
        parsed = Descriptions.model_validate_json(reply.strip())
    except ValidationError as exc:
        raise ModelError(f"invalid model output ({exc.error_count()} errors)") from exc
    added = 0
    for c in parsed.columns:
        if c.name in props:
            props[c.name]["description"] = (
                f"Suggested by a model: {c.description.strip()} {props[c.name]['description']}"
            )
            added += 1
    return added


def to_yaml(doc: dict[str, Any]) -> str:
    import yaml

    header = "# DRAFT generated by `pactline draft`: review before use. Never activated automatically.\n"
    return header + yaml.safe_dump(
        json.loads(json.dumps(doc, default=str)), sort_keys=False, allow_unicode=True
    )
