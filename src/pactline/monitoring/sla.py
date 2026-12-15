"""SLA checks from the contract (FR-15): freshness from `slaProperties` latency, volume from the
`rowCount` dataset rules.

Freshness is measured **as of** a point in time that the caller supplies. A pipeline partition
passes the end of its window (an hourly batch: the end of that hour), so a replayed historical
feed is judged on the simulated clock, not on today's date. Age = as-of time minus the newest value
of the SLA's `element` column among published rows up to and including the batch.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import duckdb

from pactline.contracts.models import Contract, SchemaObject, Severity
from pactline.engine.datasets import DatasetResult, compare
from pactline.engine.sql import q, qualified

UNIT_SECONDS = {
    "s": 1, "sec": 1, "second": 1, "seconds": 1,
    "m": 60, "min": 60, "minute": 60, "minutes": 60,
    "h": 3600, "hr": 3600, "hour": 3600, "hours": 3600,
    "d": 86400, "day": 86400, "days": 86400,
    "w": 604800, "week": 604800, "weeks": 604800,
}  # fmt: skip


@dataclass(frozen=True)
class SlaResult:
    id: str
    kind: str  # the SLA property: latency | rowCount | frequency | ...
    element: str | None
    passed: bool | None  # None = not evaluated
    observed: float | None  # in `unit` (latency) or rows (rowCount)
    threshold: Any
    unit: str | None
    detail: str = ""
    severity: Severity = Severity.ERROR

    @property
    def breached(self) -> bool:
        return self.passed is False


def _as_datetime(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    return None


def freshness(
    con: duckdb.DuckDBPyConnection,
    contract: Contract,
    obj: SchemaObject,
    as_of: datetime,
    up_to_batch: str | None = None,
) -> list[SlaResult]:
    """Evaluate every SLA of `contract` that belongs to `obj`. `up_to_batch` limits the published
    rows to batches that sort at or before it (a partition's view, `engine.scope`)."""
    out: list[SlaResult] = []
    for sla in contract.sla:
        sla_id = sla.id or sla.property
        element_obj, _, column = (sla.element or "").rpartition(".")
        if element_obj and element_obj != obj.name:
            continue
        if sla.property != "latency":
            out.append(
                SlaResult(
                    sla_id, sla.property, sla.element, None, None, sla.value, sla.unit,
                    f"{sla.property} is not evaluated; freshness and volume cover delivery",
                )
            )  # fmt: skip
            continue
        seconds = UNIT_SECONDS.get((sla.unit or "").lower())
        if not column or column not in obj.column_names or seconds is None:
            out.append(
                SlaResult(
                    sla_id, "latency", sla.element, None, None, sla.value, sla.unit,
                    "latency needs an element column of this object and a time unit",
                )
            )  # fmt: skip
            continue
        where, params = "", {}
        if up_to_batch is not None:
            where, params = 'WHERE "_batch_id" <= $b', {"b": up_to_batch}
        row = con.execute(
            f"SELECT max({q(column)}) FROM {qualified('silver', obj.name)} {where}", params
        ).fetchone()
        newest = _as_datetime(row[0] if row else None)
        if newest is None:
            out.append(
                SlaResult(
                    sla_id, "latency", sla.element, False, None, sla.value, sla.unit, "no published rows yet"
                )
            )
            continue
        age = (as_of - newest).total_seconds() / seconds
        passed = age <= float(sla.value)
        detail = f"newest {column} = {newest:%Y-%m-%d %H:%M:%S}, as of {as_of:%Y-%m-%d %H:%M:%S}"
        out.append(
            SlaResult(sla_id, "latency", sla.element, passed, round(age, 3), sla.value, sla.unit, detail)
        )
    return out


def volume(datasets: Sequence[DatasetResult]) -> list[SlaResult]:
    """The batch's `rowCount` dataset rules, reported as volume SLAs."""
    return [
        SlaResult(d.id, "rowCount", None, d.passed, d.observed, d.threshold, "rows", d.detail, d.severity)
        for d in datasets
        if d.kind == "rowCount"
    ]


def missing_delivery(obj: SchemaObject) -> list[DatasetResult]:
    """`rowCount` rules evaluated for a batch that never arrived (0 rows)."""
    out = []
    for rule in obj.quality:
        if rule.metric == "rowCount" and rule.operator:
            op, expected = rule.operator
            out.append(
                DatasetResult(
                    rule.id,
                    "rowCount",
                    rule.severity,
                    compare(op, 0.0, expected),
                    0.0,
                    expected,
                    "no delivery",
                )
            )
    return out
