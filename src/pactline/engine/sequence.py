"""Compile Pactline extension rules (`type: custom, engine: pactline`), spec §4.2.

Sequence rules run over the frame = batch rows + carried-in silver context rows, ordered per
partition. Each returns its predicates plus the context it needs (`CarryIn`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pactline.contracts.models import QualityRule
from pactline.engine.rules import (
    CarryIn,
    CompileContext,
    CompileError,
    Helper,
    RowRule,
    duration_minutes,
    f,
    require_numeric,
)
from pactline.engine.sql import literal_int, q


def _seq(impl: Mapping[str, Any]) -> tuple[tuple[str, ...], str]:
    return tuple(impl["partitionBy"]), impl["orderBy"]


def _monotonic(ctx: CompileContext, rule: QualityRule, impl: Mapping[str, Any]) -> list[RowRule]:
    part, order = _seq(impl)
    col = impl["column"]
    lag = ctx.shared(1, f"lag({q(col)}) OVER {ctx.window(part, order)}")
    op = "<=" if impl.get("strict", True) else "<"
    pred = f"{f(col)} {op} _f.{lag.name}"
    return [RowRule(rule.id, rule.id, "monotonic", rule.severity, pred, [lag])]


def _max_gap(ctx: CompileContext, rule: QualityRule, impl: Mapping[str, Any]) -> list[RowRule]:
    part, order = _seq(impl)
    col = impl["column"]
    require_numeric(ctx, rule.id, col)
    lag = ctx.shared(1, f"lag({q(col)}) OVER {ctx.window(part, order)}")
    pred = f"{f(col)} - _f.{lag.name} > {ctx.params.add(impl['maxGap'])}"
    return [RowRule(rule.id, rule.id, "maxGap", rule.severity, pred, [lag])]


def _rate_of_change(ctx: CompileContext, rule: QualityRule, impl: Mapping[str, Any]) -> list[RowRule]:
    """Absolute: |x - previous| > maxAbsDelta.
    Relative: |x - median of the previous `window` values| > factor x median of the previous
    `window` absolute deltas, once `window` deltas exist. Using the rolling median as the
    reference (not the previous value) keeps a single spike from also failing the row after it
    (defect D-006)."""
    part, order = _seq(impl)
    col = impl["column"]
    require_numeric(ctx, rule.id, col)
    w = ctx.window(part, order)
    helpers: list[Helper] = []
    preds: list[str] = []
    if "maxAbsDelta" in impl:
        lag = ctx.shared(1, f"lag({q(col)}) OVER {w}")
        helpers.append(lag)
        preds.append(f"abs({f(col)} - _f.{lag.name}) > {ctx.params.add(impl['maxAbsDelta'])}")
    if "relativeFactor" in impl:
        n = literal_int(impl.get("window", 20))
        frame = f"ROWS BETWEEN {n} PRECEDING AND 1 PRECEDING"
        delta = ctx.helper(1, f"abs({q(col)} - lag({q(col)}) OVER {w})")
        ref = ctx.helper(1, f"median({q(col)}) OVER {ctx.window(part, order, frame)}")
        md = ctx.helper(2, f"median({q(delta.name)}) OVER {ctx.window(part, order, frame)}")
        nd = ctx.helper(2, f"count({q(delta.name)}) OVER {ctx.window(part, order, frame)}")
        helpers += [delta, ref, md, nd]
        factor = ctx.params.add(impl["relativeFactor"])
        preds.append(
            f"(_f.{nd.name} >= {n} AND _f.{md.name} > 0 "
            f"AND abs({f(col)} - _f.{ref.name}) > {factor} * _f.{md.name})"
        )
    return [RowRule(rule.id, rule.id, "rateOfChange", rule.severity, " OR ".join(preds), helpers)]


def _stuck_value(ctx: CompileContext, rule: QualityRule, impl: Mapping[str, Any]) -> list[RowRule]:
    """Gaps and islands per column: a run is a maximal sequence of values within `tolerance` of
    the previous one; every row of a run of `minRunLength` or more fails, reported per column.

    Run length = (position where the next run starts - 1) - (position where this run started) + 1.
    Both positions are found with `last_value`/`first_value ... IGNORE NULLS` over the start
    positions, about twice as fast as the equivalent framed `max`/`min` (performance report §2).
    Every expression uses the same partition and order, so DuckDB sorts the frame once for all
    columns instead of once per column (D-007, NFR-03)."""
    part, order = _seq(impl)
    w = ctx.window(part, order)
    before = ctx.window(part, order, "ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW")
    after = ctx.window(part, order, "ROWS BETWEEN 1 FOLLOWING AND UNBOUNDED FOLLOWING")
    pos = ctx.shared(1, f"row_number() OVER {w}")
    size = ctx.shared(
        1,
        f"count(*) OVER {ctx.window(part, order, 'ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING')}",
    )
    tol = ctx.params.add(impl.get("tolerance", 0))
    min_run = ctx.params.add(int(impl["minRunLength"]))
    out: list[RowRule] = []
    for col in impl["columns"]:
        require_numeric(ctx, rule.id, col)
        c = q(col)
        # A run starts where the value or the previous one is NULL, or it moved by more than `tol`.
        starts = ctx.helper(
            1, f"CASE WHEN coalesce(abs({c} - lag({c}) OVER {w}) > {tol}, TRUE) THEN 1 ELSE 0 END"
        )
        start_pos = f"CASE WHEN {q(starts.name)} = 1 THEN {q(pos.name)} END"
        first = ctx.helper(2, f"last_value({start_pos} IGNORE NULLS) OVER {before}")
        nxt = ctx.helper(2, f"first_value({start_pos} IGNORE NULLS) OVER {after}")
        run = f"(coalesce(_f.{nxt.name} - 1, _f.{size.name}) - _f.{first.name} + 1)"
        pred = f"{f(col)} IS NOT NULL AND {run} >= {min_run}"
        out.append(
            RowRule(
                f"{rule.id}[{col}]",
                rule.id,
                "stuckValue",
                rule.severity,
                pred,
                [pos, size, starts, first, nxt],
            )
        )
    return out


def _conditional_range(ctx: CompileContext, rule: QualityRule, impl: Mapping[str, Any]) -> list[RowRule]:
    col = impl["column"]
    branches = []
    for case in impl["cases"]:
        cond = " AND ".join(
            f"{f(w['column'])} BETWEEN {ctx.params.add(w['between'][0])} AND {ctx.params.add(w['between'][1])}"
            for w in case["when"]
        )
        fails = []
        if "minimum" in case:
            fails.append(f"{f(col)} < {ctx.params.add(case['minimum'])}")
        if "maximum" in case:
            fails.append(f"{f(col)} > {ctx.params.add(case['maximum'])}")
        branches.append(f"WHEN {cond} THEN ({' OR '.join(fails)})")
    unmatched = "TRUE" if impl.get("unmatched", "fail") == "fail" else "FALSE"
    pred = f"{f(col)} IS NOT NULL AND (CASE {' '.join(branches)} ELSE {unmatched} END)"
    return [RowRule(rule.id, rule.id, "conditionalRange", rule.severity, pred)]


def _late_arrival(ctx: CompileContext, rule: QualityRule, impl: Mapping[str, Any]) -> list[RowRule]:
    col = impl["eventTimeColumn"]
    minutes = duration_minutes(impl["allowedLateness"])
    if ctx.watermark is None:
        return [
            RowRule(
                rule.id,
                rule.id,
                "lateArrival",
                rule.severity,
                "FALSE",
                note="no watermark yet; not evaluated",
            )
        ]
    wm = ctx.params.add(ctx.watermark)
    m = ctx.params.add(minutes)
    pred = f"{f(col)} < CAST({wm} AS TIMESTAMP) - to_minutes(CAST({m} AS BIGINT))"
    return [RowRule(rule.id, rule.id, "lateArrival", rule.severity, pred)]


_COMPILERS = {
    "monotonic": _monotonic,
    "maxGap": _max_gap,
    "rateOfChange": _rate_of_change,
    "stuckValue": _stuck_value,
    "conditionalRange": _conditional_range,
    "lateArrival": _late_arrival,
}


def _needed_rows(impl: Mapping[str, Any]) -> int:
    """Minimum context a rule needs; `lookbackRows` can raise it but never lower it."""
    rt = impl["ruleType"]
    need = 1
    if rt == "stuckValue":
        need = int(impl["minRunLength"]) - 1
    elif rt == "rateOfChange" and "relativeFactor" in impl:
        need = int(impl.get("window", 20)) + 1
    return max(need, int(impl.get("lookbackRows", 0)))


def compile_extension(ctx: CompileContext, rule: QualityRule) -> tuple[list[RowRule], CarryIn | None]:
    impl = rule.implementation or {}
    compiler = _COMPILERS.get(impl.get("ruleType", ""))
    if compiler is None:
        raise CompileError(f"{rule.id}: unknown ruleType {impl.get('ruleType')!r}")
    rules = compiler(ctx, rule, impl)
    carry = None
    if "partitionBy" in impl:
        part, order = _seq(impl)
        carry = CarryIn(part, order, _needed_rows(impl))
    return rules, carry
