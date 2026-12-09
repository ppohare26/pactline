"""Semantic lint: the checks JSON Schema cannot express (T-CON-005, T-SEC-001).

Runs on the raw document after both schema validations pass. Returns human-readable problems; an
empty list means the contract is safe to compile.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from pactline.contracts.types import UnsupportedTypeError, resolve

SUPPORTED_API_VERSIONS = frozenset({"v3.2.0"})
SEQUENCE_RULES = frozenset({"monotonic", "maxGap", "stuckValue", "rateOfChange"})
IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
SQL_PLACEHOLDER = re.compile(r"\$\{([^}]*)\}")
SCHEMA_FAILURE_MODES = frozenset({"blockBatch", "quarantineAll"})


def columns_in(impl: Mapping[str, Any]) -> list[str]:
    """Every column name an extension rule refers to."""
    cols: list[str] = []
    for key in ("column", "orderBy", "eventTimeColumn"):
        if key in impl:
            cols.append(impl[key])
    cols.extend(impl.get("partitionBy", []))
    cols.extend(impl.get("columns", []))
    for case in impl.get("cases", []):
        cols.extend(cond["column"] for cond in case.get("when", []))
    return cols


def _is_varying(prop: Mapping[str, Any]) -> bool:
    return any(
        c.get("property") == "varyingByDesign" and c.get("value") is True
        for c in prop.get("customProperties", [])
    )


def _lint_property(oname: str, prop: Mapping[str, Any], known: Mapping[str, set[str]]) -> list[str]:
    errors: list[str] = []
    pname = prop["name"]
    if not IDENTIFIER.match(pname):
        errors.append(f"{oname}: property name {pname!r} is not a safe identifier ({IDENTIFIER.pattern})")
    try:
        resolve(prop.get("physicalType"), prop.get("logicalType"))
    except UnsupportedTypeError as exc:
        errors.append(f"{oname}.{pname}: {exc}")
    pattern = (prop.get("logicalTypeOptions") or {}).get("pattern")
    if pattern is not None:
        try:
            re.compile(pattern)
        except re.error as exc:
            errors.append(f"{oname}.{pname}: pattern does not compile ({exc})")
    for rel in prop.get("relationships", []):
        target = rel.get("to", "")
        t_obj, _, t_col = target.partition(".")
        if t_obj not in known or t_col not in known[t_obj]:
            errors.append(f"{oname}.{pname}: relationship target {target!r} not found in any contract")
    return errors


def _lint_rule(
    where: str, rule: Mapping[str, Any], props: Mapping[str, Mapping[str, Any]], varying: set[str]
) -> list[str]:
    errors: list[str] = []
    rid = rule.get("id")
    if rule.get("severity") not in {"error", "warning", "info"}:
        errors.append(f"{where}: severity must be error, warning or info (got {rule.get('severity')!r})")
    for col in (rule.get("arguments") or {}).get("properties", []):
        if col not in props:
            errors.append(f"{where}: argument column {col!r} is not a declared property")

    # Metric names and the presence of an operator are enforced by the ODCS schema itself.
    rtype = rule.get("type", "library")
    if rtype == "sql":
        bad = [p for p in SQL_PLACEHOLDER.findall(rule.get("query", "")) if p != "object"]
        if bad:
            errors.append(f"{where}: only the ${{object}} placeholder is allowed in sql rules (found {bad})")
    if rtype == "custom" and rule.get("engine") == "pactline":
        impl = rule.get("implementation") or {}
        for col in columns_in(impl):
            if col not in props:
                errors.append(f"{where} ({rid}): column {col!r} is not a declared property")
        if impl.get("ruleType") == "stuckValue":
            for col in impl.get("columns", []):
                if col in props and col not in varying:
                    errors.append(
                        f"{where} ({rid}): {col!r} is not declared varyingByDesign=true; "
                        "stuck-value rules must not target constant-by-design channels"
                    )
        if impl.get("ruleType") in SEQUENCE_RULES and "lookbackRows" not in impl:
            errors.append(f"{where} ({rid}): sequence rules must set lookbackRows explicitly")
    return errors


def semantic_lint(doc: Mapping[str, Any], known: Mapping[str, set[str]]) -> list[str]:
    """Lint one contract. `known` maps every object name (across all contracts) to its columns."""
    errors: list[str] = []
    if doc.get("apiVersion") not in SUPPORTED_API_VERSIONS:
        errors.append(
            f"apiVersion {doc.get('apiVersion')!r} not supported (supported: {sorted(SUPPORTED_API_VERSIONS)})"
        )
    for cp in doc.get("customProperties", []):
        if cp.get("property") == "schemaFailureMode" and cp.get("value") not in SCHEMA_FAILURE_MODES:
            errors.append(f"schemaFailureMode must be one of {sorted(SCHEMA_FAILURE_MODES)}")

    rule_ids: set[str] = set()
    for obj in doc.get("schema", []):
        oname = obj["name"]
        if not IDENTIFIER.match(oname):
            errors.append(f"object name {oname!r} is not a safe identifier ({IDENTIFIER.pattern})")
        props = {p["name"]: p for p in obj.get("properties", [])}
        varying = {n for n, p in props.items() if _is_varying(p)}

        pk_positions = sorted(p.get("primaryKeyPosition", -1) for p in props.values() if p.get("primaryKey"))
        if pk_positions and pk_positions != list(range(1, len(pk_positions) + 1)):
            errors.append(f"{oname}: primaryKeyPosition values {pk_positions} are not 1..n")

        for prop in props.values():
            errors.extend(_lint_property(oname, prop, known))

        for i, rule in enumerate(obj.get("quality", [])):
            where = f"{oname}/quality/{i}"
            rid = rule.get("id")
            if not rid:
                errors.append(f"{where}: Pactline requires every quality rule to have an id")
            elif rid in rule_ids:
                errors.append(f"{where}: duplicate rule id {rid!r}")
            else:
                rule_ids.add(rid)
            errors.extend(_lint_rule(where, rule, props, varying))
    return errors
