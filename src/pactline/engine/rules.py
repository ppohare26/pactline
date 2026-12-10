"""Compile contract rules to SQL failure predicates (rule compilation spec §4).

A compiled `RowRule` has a failure predicate that is TRUE when a row violates the rule. NULL means
"not failing", except for `required`. Predicates refer to columns as `_f."col"`, where `_f` is the
evaluated frame in the single-pass query; helper window expressions they need are declared as
`Helper`s and computed in earlier layers of that query.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pactline.contracts.models import Property, SchemaObject, Severity
from pactline.contracts.types import resolve
from pactline.engine.scope import Scope, own_rows, target_rows
from pactline.engine.sql import Params, q

NUMERIC = frozenset({"TINYINT", "SMALLINT", "INTEGER", "BIGINT", "FLOAT", "DOUBLE"})
TEMPORAL = frozenset({"DATE", "TIMESTAMP"})
SILVER = "silver"


class CompileError(ValueError):
    pass


@dataclass(frozen=True)
class Helper:
    name: str
    layer: int  # 1..3; a helper may only use helpers from lower layers
    expr: str


@dataclass
class RowRule:
    key: str
    source_id: str  # contract rule id, or the implicit key
    kind: str
    severity: Severity
    predicate: str
    helpers: list[Helper] = field(default_factory=list)
    note: str | None = None  # e.g. why the rule was not evaluated this run


@dataclass(frozen=True)
class CarryIn:
    partition_by: tuple[str, ...]
    order_by: str
    rows: int


@dataclass
class CompileContext:
    obj: SchemaObject
    params: Params
    existing_silver: Collection[str]
    watermark: datetime | None = None
    batch_id: str = ""
    scope: Scope = field(default_factory=Scope)
    _helper_count: int = 0

    def __post_init__(self) -> None:
        self.types: dict[str, str] = {
            p.name: resolve(p.physical_type, p.logical_type) for p in self.obj.properties
        }

    def helper(self, layer: int, expr: str) -> Helper:
        self._helper_count += 1
        return Helper(f"_h{self._helper_count}", layer, expr)

    def shared(self, layer: int, expr: str) -> Helper:
        """A helper reused by every rule that needs the same expression (computed once)."""
        cache = self.__dict__.setdefault("_shared", {})
        if (layer, expr) not in cache:
            cache[(layer, expr)] = self.helper(layer, expr)
        found: Helper = cache[(layer, expr)]
        return found

    def window(self, partition_by: tuple[str, ...], order_by: str, frame: str = "") -> str:
        """Window spec with a deterministic tie-break, so shuffled input routes the same (T-PROP-003)."""
        ties = [c for c in self.obj.primary_key if c != order_by]
        order = ", ".join([q(order_by), *(q(c) for c in ties), '"_row_hash"'])
        part = f"PARTITION BY {', '.join(q(c) for c in partition_by)} " if partition_by else ""
        return f"({part}ORDER BY {order}{' ' + frame if frame else ''})"

    def silver_table(self, name: str) -> str:
        """The object's own published rows, or a relationship target, as this run may see them."""
        if name == self.obj.name:
            return own_rows(SILVER, name, self.batch_id, self.scope)
        return target_rows(name, self.scope)


def f(col: str) -> str:
    """Column reference in a predicate."""
    return f"_f.{q(col)}"


def _bound_value(ctx: CompileContext, col: str, value: Any) -> str:
    ph = ctx.params.add(value)
    t = ctx.types[col]
    return f"CAST({ph} AS {t})" if t in TEMPORAL else ph


def _implicit_for(ctx: CompileContext, p: Property) -> list[RowRule]:
    o, c, col = ctx.obj.name, p.name, f(p.name)
    key = f"{o}.{c}"
    rules: list[RowRule] = []

    def add(kind: str, pred: str, helpers: list[Helper] | None = None) -> None:
        rules.append(RowRule(f"{key}:{kind}", f"{key}:{kind}", kind, p.severity, pred, helpers or []))

    if p.required:
        add("required", f"{col} IS NULL")
    opts = p.options
    bounds = []
    if "minimum" in opts:
        bounds.append(f"{col} < {_bound_value(ctx, c, opts['minimum'])}")
    if "exclusiveMinimum" in opts:
        bounds.append(f"{col} <= {_bound_value(ctx, c, opts['exclusiveMinimum'])}")
    if "maximum" in opts:
        bounds.append(f"{col} > {_bound_value(ctx, c, opts['maximum'])}")
    if "exclusiveMaximum" in opts:
        bounds.append(f"{col} >= {_bound_value(ctx, c, opts['exclusiveMaximum'])}")
    if bounds:
        add("range", " OR ".join(bounds))
    if "pattern" in opts:
        add("pattern", f"NOT regexp_full_match(CAST({col} AS VARCHAR), {ctx.params.add(opts['pattern'])})")
    lengths = []
    if "minLength" in opts:
        lengths.append(f"length({col}) < {ctx.params.add(int(opts['minLength']))}")
    if "maxLength" in opts:
        lengths.append(f"length({col}) > {ctx.params.add(int(opts['maxLength']))}")
    if lengths:
        add("length", " OR ".join(lengths))
    if p.enum is not None:
        values = ", ".join(ctx.params.add(v) for v in p.enum)
        add("enum", f"CAST({col} AS VARCHAR) NOT IN ({values})")
    if p.unique:
        h = ctx.helper(1, f'sum(CASE WHEN "_is_context" THEN 0 ELSE 1 END) OVER (PARTITION BY {q(c)})')
        silver = ctx.silver_table(o)
        add(
            "unique",
            f"{col} IS NOT NULL AND (_f.{h.name} > 1 OR EXISTS "
            f"(SELECT 1 FROM {silver} _s WHERE _s.{q(c)} = {col}))",
            [h],
        )
    for target in p.relationships:
        t_obj, _, t_col = target.partition(".")
        if t_obj not in ctx.existing_silver:
            raise CompileError(
                f"{key}: relationship target silver.{t_obj} does not exist yet; load {t_obj} before "
                f"checking {o}"
            )
        add(
            "fk",
            f"{col} IS NOT NULL AND NOT EXISTS "
            f"(SELECT 1 FROM {ctx.silver_table(t_obj)} _t WHERE _t.{q(t_col)} = {col})",
        )
    return rules


def _primary_key_rule(ctx: CompileContext) -> RowRule | None:
    pk = ctx.obj.primary_key
    if not pk:
        return None
    o = ctx.obj.name
    part = ", ".join(q(c) for c in pk)
    batch_hash = 'CASE WHEN "_is_context" THEN NULL ELSE "_row_hash" END'
    lo = ctx.helper(1, f"min({batch_hash}) OVER (PARTITION BY {part})")
    hi = ctx.helper(1, f"max({batch_hash}) OVER (PARTITION BY {part})")
    same_key = " AND ".join(f"_s.{q(c)} = {f(c)}" for c in pk)
    key = f"{o}.{'+'.join(pk)}:pk_conflict"
    pred = (
        f"_f.{lo.name} <> _f.{hi.name} OR EXISTS (SELECT 1 FROM {ctx.silver_table(o)} _s "
        f'WHERE {same_key} AND _s."_row_hash" <> _f."_row_hash")'
    )
    return RowRule(key, key, "pk_conflict", Severity.ERROR, pred, [lo, hi])


def compile_implicit(ctx: CompileContext) -> list[RowRule]:
    rules: list[RowRule] = []
    for p in ctx.obj.properties:
        rules.extend(_implicit_for(ctx, p))
    pk_rule = _primary_key_rule(ctx)
    if pk_rule:
        rules.append(pk_rule)
    return rules


_DURATION = re.compile(r"^PT(?:(\d+)H)?(?:(\d+)M)?$")


def duration_minutes(value: str) -> int:
    m = _DURATION.match(value)
    if not m or not (m[1] or m[2]):
        raise CompileError(f"unsupported duration {value!r}; use PT<h>H<m>M")
    return int(m[1] or 0) * 60 + int(m[2] or 0)


def require_numeric(ctx: CompileContext, rule_id: str, col: str) -> None:
    if ctx.types[col] not in NUMERIC:
        raise CompileError(f"{rule_id}: column {col!r} must be numeric (is {ctx.types[col]})")


def params_snapshot(params: Params) -> Mapping[str, Any]:
    return dict(params.values)
