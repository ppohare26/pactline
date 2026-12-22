"""Batch profile for anomaly baselines (FR-16): one aggregate pass over an incoming batch.

Metrics, all over every row received (duplicates included, before any rule):

* `null_rate:<column>` for every contract column;
* `mean:<column>` for every numeric column declared `varyingByDesign: true` (the key sensors).

Volume comes from the run's counts (`rows_distinct`, in `store.runs`). The same expressions serve the engine (one
batch) and the false-positive study (`GROUP BY` batch over months of history).
"""

from __future__ import annotations

import math

import duckdb

from pactline.contracts.models import SchemaObject
from pactline.engine.sql import q
from pactline.engine.warehouse import contract_columns

# Parallel float sums differ in the last bits from run to run; 6 decimals keep a rerun's metrics,
# and so its anomaly verdicts, identical (and are far finer than any sensor's resolution).
MEAN_DECIMALS = 6
NUMERIC = ("DOUBLE", "FLOAT", "REAL", "DECIMAL", "INTEGER", "BIGINT", "SMALLINT", "TINYINT", "HUGEINT")


def is_numeric(duck_type: str) -> bool:
    return duck_type.upper().startswith(NUMERIC)


def profile_exprs(obj: SchemaObject) -> list[tuple[str, str]]:
    """(metric name, aggregate SQL) pairs for `obj`; column names are quoted identifiers."""
    types = dict(contract_columns(obj))
    out = [
        (f"null_rate:{p.name}", f"avg(CASE WHEN {q(p.name)} IS NULL THEN 1.0 ELSE 0.0 END)")
        for p in obj.properties
    ]
    out += [
        (f"mean:{p.name}", f"round(avg(TRY_CAST({q(p.name)} AS DOUBLE)), {MEAN_DECIMALS})")
        for p in obj.properties
        if p.varying_by_design is True and is_numeric(types[p.name])
    ]
    return out


def batch_profile(con: duckdb.DuckDBPyConnection, obj: SchemaObject, relation_sql: str) -> dict[str, float]:
    """Profile one batch. An empty batch has no profile (every aggregate would be NULL)."""
    exprs = profile_exprs(obj)
    row = con.execute(f"SELECT {', '.join(sql for _, sql in exprs)} FROM {relation_sql}").fetchone()
    if row is None:  # pragma: no cover - an aggregate always returns one row
        return {}
    return {
        name: float(v)
        for (name, _), v in zip(exprs, row, strict=True)
        if v is not None and math.isfinite(float(v))
    }
