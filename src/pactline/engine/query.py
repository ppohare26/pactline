"""Assemble the single-pass evaluation query (spec §4.3, ADR-0009)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from pactline.contracts.models import SchemaObject, Severity
from pactline.engine.rules import CarryIn, RowRule
from pactline.engine.scope import Scope, own_rows
from pactline.engine.sql import Params, literal_int, q, qcols

MAX_LAYER = 3


def row_hash_expr(
    columns: Sequence[tuple[str, str]], source_alias: str, present: set[str], lenient: bool
) -> str:
    """sha256 of the canonical JSON of the contract columns (keys sorted, types normalised)."""
    parts = [f"{q(n)} := {cast_expr(n, t, source_alias, present, lenient)}" for n, t in sorted(columns)]
    return f"sha256(to_json(struct_pack({', '.join(parts)})))"


def cast_expr(name: str, dtype: str, alias: str, present: set[str], lenient: bool) -> str:
    if name not in present:
        return f"CAST(NULL AS {dtype})"
    fn = "TRY_CAST" if lenient else "CAST"
    return f"{fn}({alias}.{q(name)} AS {dtype})"


def stage_sql(
    columns: Sequence[tuple[str, str]],
    relation_sql: str,
    present: set[str],
    pk: Sequence[str],
    params: Params,
    batch_id: str,
    lenient: bool = False,
) -> str:
    """Typed copy of the batch with `_row_hash`, `_batch_id` and `_dup_rank` (1 = first copy)."""
    casts = [f"{cast_expr(n, t, '_b', present, lenient)} AS {q(n)}" for n, t in columns]
    dup_part = qcols(pk) + ', "_row_hash"' if pk else '"_row_hash"'
    inner = (
        f'SELECT {", ".join(casts)}, {row_hash_expr(columns, "_b", present, lenient)} AS "_row_hash", '
        f'CAST({params.add(batch_id)} AS VARCHAR) AS "_batch_id" FROM {relation_sql} _b'
    )
    return f'SELECT *, row_number() OVER (PARTITION BY {dup_part} ORDER BY "_row_hash") AS "_dup_rank" FROM ({inner})'


def dedup_flag_sql(obj: SchemaObject, stage: str, batch_id: str = "", scope: Scope | None = None) -> str:
    """Mark exact duplicates: a later copy within the batch, or a row already stored with the same
    key and payload in silver or quarantine (spec §7)."""
    key = list(obj.primary_key) or []
    conds = [f"_x.{q(c)} = _r.{q(c)}" for c in key] + ['_x."_row_hash" = _r."_row_hash"']
    on = " AND ".join(conds)
    seen = " OR ".join(
        f"EXISTS (SELECT 1 FROM {own_rows(layer, obj.name, batch_id, scope or Scope())} _x WHERE {on})"
        for layer in ("silver", "quarantine")
    )
    return f'SELECT _r.*, ("_dup_rank" > 1 OR {seen}) AS "_dup" FROM {q(stage)} _r'


def _carry_sql(obj: SchemaObject, cols: str, ci: CarryIn, silver: str) -> str:
    order = ", ".join(
        [
            f"{q(ci.order_by)} DESC",
            *(f"{q(c)} DESC" for c in obj.primary_key if c != ci.order_by),
            '"_row_hash" DESC',
        ]
    )
    match = " AND ".join(f"_bb.{q(c)} = _s.{q(c)}" for c in ci.partition_by)
    return (
        f'SELECT {cols}, "_row_hash", "_batch_id", TRUE AS "_is_context" FROM ('
        f'SELECT _s.*, row_number() OVER (PARTITION BY {qcols(ci.partition_by)} ORDER BY {order}) AS "_rn" '
        f"FROM {silver} _s WHERE EXISTS (SELECT 1 FROM batch _bb WHERE {match})"
        f') WHERE "_rn" <= {literal_int(ci.rows)}'
    )


def _rule_list(rules: Iterable[RowRule], params: Params) -> str:
    items = [f"CASE WHEN ({r.predicate}) THEN {params.add(r.key)} END" for r in rules]
    if not items:
        return "CAST([] AS VARCHAR[])"
    return f"list_filter([{', '.join(items)}], lambda x: x IS NOT NULL)"


def eval_sql(
    obj: SchemaObject,
    stage: str,
    rules: list[RowRule],
    carry: list[CarryIn],
    params: Params,
    silver: str | None = None,
) -> str:
    """`silver` is the relation carry-in rows come from (the scoped own-rows relation)."""
    silver = silver or own_rows("silver", obj.name, "", Scope())
    cols = qcols(obj.column_names)
    ctes = [
        f'batch AS (SELECT {cols}, "_row_hash", "_batch_id", FALSE AS "_is_context" FROM {q(stage)} WHERE NOT "_dup")'
    ]
    unique_carry = list(dict.fromkeys(carry))
    if unique_carry:
        ctes.append(
            "carry AS (" + " UNION ".join(_carry_sql(obj, cols, c, silver) for c in unique_carry) + ")"
        )
        ctes.append("frame AS (SELECT * FROM batch UNION ALL SELECT * FROM carry)")
    else:
        ctes.append("frame AS (SELECT * FROM batch)")
    prev = "frame"
    for layer in range(1, MAX_LAYER + 1):
        helpers = [h for r in rules for h in r.helpers if h.layer == layer]
        extra = "".join(f", {h.expr} AS {q(h.name)}" for h in dict.fromkeys(helpers))
        ctes.append(f"l{layer} AS (SELECT *{extra} FROM {prev})")
        prev = f"l{layer}"
    by_sev = {s: [r for r in rules if r.severity is s] for s in Severity}
    select = (
        f'SELECT {", ".join(f"_f.{q(c)}" for c in obj.column_names)}, _f."_row_hash", _f."_batch_id", '
        f'_f."_is_context", {_rule_list(by_sev[Severity.ERROR], params)} AS "_failed_rules", '
        f'{_rule_list(by_sev[Severity.WARNING], params)} AS "_warned_rules", '
        f'{_rule_list(by_sev[Severity.INFO], params)} AS "_info_rules" FROM {prev} _f'
    )
    return "WITH " + ",\n".join(ctes) + "\n" + select
