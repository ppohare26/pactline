"""Phase 4: dataset-level checks (spec §5). They produce results; they never move rows."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import duckdb

from pactline.contracts.models import QualityRule, SchemaObject, Severity
from pactline.engine.sandbox import SandboxError, run_sql_rule
from pactline.engine.sql import q, qcols, qualified


@dataclass(frozen=True)
class DatasetResult:
    id: str
    kind: str  # library metric name, "sql", "text" or "custom"
    severity: Severity
    passed: bool | None  # None = not evaluated
    observed: float | None
    threshold: Any
    detail: str = ""


def compare(op: str, observed: float, expected: Any) -> bool:
    match op:
        case "mustBe":
            return math.isclose(observed, float(expected))
        case "mustNotBe":
            return not math.isclose(observed, float(expected))
        case "mustBeGreaterThan":
            return observed > float(expected)
        case "mustBeGreaterOrEqualTo":
            return observed >= float(expected)
        case "mustBeLessThan":
            return observed < float(expected)
        case "mustBeLessOrEqualTo":
            return observed <= float(expected)
        case "mustBeBetween":
            return float(expected[0]) <= observed <= float(expected[1])
        case "mustNotBeBetween":
            return not float(expected[0]) <= observed <= float(expected[1])
    raise ValueError(f"unknown operator {op!r}")


def _one(con: duckdb.DuckDBPyConnection, sql: str, params: dict[str, Any] | None = None) -> float:
    row = con.execute(sql, params or {}).fetchone()
    return float(row[0]) if row and row[0] is not None else 0.0


def _metric(
    con: duckdb.DuckDBPyConnection,
    obj: SchemaObject,
    rule: QualityRule,
    rows: str,
    rows_in: int,
    silver: str,
) -> float:
    args = rule.arguments
    cols: list[str] = list(args.get("properties", []))
    total = _one(con, f"SELECT count(*) FROM {q(rows)}")
    match rule.metric:
        case "rowCount":
            return float(rows_in)
        case "nullValues":
            col = q(cols[0]) if cols else None
            nulls = _one(con, f"SELECT count(*) FILTER (WHERE {col} IS NULL) FROM {q(rows)}") if col else 0.0
            return _maybe_percent(rule, nulls, total)
        case "missingValues":
            col = q(cols[0])
            missing = [str(v) for v in args.get("missingValues", [])]
            n = _one(
                con,
                f"SELECT count(*) FILTER (WHERE {col} IS NULL OR list_contains($m, CAST({col} AS VARCHAR))) "
                f"FROM {q(rows)}",
                {"m": missing},
            )
            return _maybe_percent(rule, n, total)
        case "invalidValues":
            col = q(cols[0])
            conds = []
            params: dict[str, Any] = {}
            if "validValues" in args:
                params["v"] = [str(v) for v in args["validValues"]]
                conds.append(f"NOT list_contains($v, CAST({col} AS VARCHAR))")
            if "pattern" in args:
                params["p"] = args["pattern"]
                conds.append(f"NOT regexp_full_match(CAST({col} AS VARCHAR), $p)")
            where = " OR ".join(conds) or "FALSE"
            n = _one(
                con, f"SELECT count(*) FILTER (WHERE {col} IS NOT NULL AND ({where})) FROM {q(rows)}", params
            )
            return _maybe_percent(rule, n, total)
        case "duplicateValues":
            key = cols or list(obj.primary_key) or list(obj.column_names)
            k = qcols(key)
            union = f"SELECT {k} FROM {q(rows)} UNION ALL SELECT {k} FROM {silver}"
            n = _one(con, f"SELECT count(*) - count(DISTINCT ({k})) FROM ({union})")
            return _maybe_percent(rule, n, total)
    raise ValueError(f"unsupported metric {rule.metric!r}")


def _maybe_percent(rule: QualityRule, count: float, total: float) -> float:
    if rule.unit == "percent":
        return 100.0 * count / total if total else 0.0
    return count


def evaluate(
    con: duckdb.DuckDBPyConnection,
    obj: SchemaObject,
    rows: str,
    rows_in: int,
    sql_timeout_s: float = 10.0,
    silver: str | None = None,
) -> list[DatasetResult]:
    """Evaluate every dataset-level rule of `obj` against the deduplicated batch in `rows`.

    `silver` is the relation of published rows the run may see (see `engine.scope`)."""
    silver = silver or qualified("silver", obj.name)
    results: list[DatasetResult] = []
    for rule in obj.quality:
        if rule.is_pactline:
            continue  # row-level; compiled into the single-pass query
        threshold = rule.operator[1] if rule.operator else None
        if rule.type == "text":
            results.append(
                DatasetResult(rule.id, "text", rule.severity, None, None, None, "text rule; not executed")
            )
            continue
        if rule.type == "custom" or rule.operator is None:
            results.append(
                DatasetResult(
                    rule.id, rule.type, rule.severity, None, None, threshold, "not supported by Pactline"
                )
            )
            continue
        kind = rule.metric or rule.type
        try:
            if rule.type == "sql":
                observed = run_sql_rule(con, rows, list(obj.column_names), rule.query or "", sql_timeout_s)
            else:
                observed = _metric(con, obj, rule, rows, rows_in, silver)
        except (SandboxError, ValueError, duckdb.Error) as exc:
            results.append(
                DatasetResult(rule.id, kind, rule.severity, None, None, threshold, f"errored: {exc}")
            )
            continue
        passed = compare(rule.operator[0], observed, threshold)
        results.append(DatasetResult(rule.id, kind, rule.severity, passed, observed, threshold))
    return results
