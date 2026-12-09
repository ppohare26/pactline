"""Validate Pactline contracts (Stage 1 design check).

Three layers, each reported separately:

1. ODCS: every contract validates against the official ODCS v3.2.0 JSON Schema
   (vendored in schemas/odcs, Apache-2.0).
2. Pactline extension: every `type: custom, engine: pactline` rule's `implementation`
   validates against schemas/pactline/pactline-rule-v1.schema.json.
3. Semantic lint: rule ids present and unique, referenced columns exist, stuck-sensor
   rules only list channels declared as varying, relationships point at a known contract
   and column, primary-key positions are contiguous.

Exit codes follow FR-21: 0 = all valid, 1 = violations found, 2 = usage/IO error.

Usage:  python scripts/validate_contracts.py [contracts_dir]

Stage 2 replaces this script with `pactline validate`; the checks move into the package.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

try:
    import yaml
    from jsonschema import Draft201909Validator, Draft202012Validator
except ImportError as exc:  # pragma: no cover
    print(f"error: missing dependency ({exc}). Install with: pip install pyyaml jsonschema")
    sys.exit(2)

ROOT = Path(__file__).resolve().parent.parent
ODCS_SCHEMA = ROOT / "schemas" / "odcs" / "odcs-json-schema-v3.2.0.json"
PACTLINE_SCHEMA = ROOT / "schemas" / "pactline" / "pactline-rule-v1.schema.json"
SUPPORTED_API_VERSIONS = {"v3.2.0"}
SEQUENCE_RULES = {"monotonic", "maxGap", "stuckValue", "rateOfChange"}


def _path(err_path: Any) -> str:
    return "/".join(str(p) for p in err_path) or "<root>"


def _columns_in(impl: dict[str, Any]) -> list[str]:
    cols: list[str] = []
    for key in ("column", "orderBy", "eventTimeColumn"):
        if key in impl:
            cols.append(impl[key])
    cols.extend(impl.get("partitionBy", []))
    cols.extend(impl.get("columns", []))
    for case in impl.get("cases", []):
        cols.extend(cond["column"] for cond in case.get("when", []))
    return cols


def semantic_lint(doc: dict[str, Any], known: dict[str, set[str]]) -> list[str]:
    errors: list[str] = []
    if doc.get("apiVersion") not in SUPPORTED_API_VERSIONS:
        errors.append(
            f"apiVersion {doc.get('apiVersion')!r} not supported "
            f"(supported: {sorted(SUPPORTED_API_VERSIONS)})"
        )

    rule_ids: set[str] = set()
    for obj in doc.get("schema", []):
        oname = obj["name"]
        props = {p["name"]: p for p in obj.get("properties", [])}
        varying = {
            n
            for n, p in props.items()
            if any(
                c.get("property") == "varyingByDesign" and c.get("value") is True
                for c in p.get("customProperties", [])
            )
        }

        pk_positions = sorted(p["primaryKeyPosition"] for p in props.values() if p.get("primaryKey"))
        if pk_positions and pk_positions != list(range(1, len(pk_positions) + 1)):
            errors.append(f"{oname}: primaryKeyPosition values {pk_positions} are not 1..n")

        for pname, prop in props.items():
            for rel in prop.get("relationships", []):
                target = rel["to"]
                t_obj, _, t_col = target.partition(".")
                if t_obj not in known or t_col not in known[t_obj]:
                    errors.append(
                        f"{oname}.{pname}: relationship target {target!r} not found in any contract"
                    )

        for i, rule in enumerate(obj.get("quality", [])):
            where = f"{oname}/quality/{i}"
            rid = rule.get("id")
            if not rid:
                errors.append(f"{where}: Pactline requires every quality rule to have an id")
            elif rid in rule_ids:
                errors.append(f"{where}: duplicate rule id {rid!r}")
            else:
                rule_ids.add(rid)

            if rule.get("severity") not in {"error", "warning", "info"}:
                errors.append(
                    f"{where}: severity must be error, warning or info (got {rule.get('severity')!r})"
                )

            for col in rule.get("arguments", {}).get("properties", []):
                if col not in props:
                    errors.append(f"{where}: argument column {col!r} is not a declared property")

            if rule.get("type") == "custom" and rule.get("engine") == "pactline":
                impl = rule["implementation"]
                for col in _columns_in(impl):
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


def main(argv: list[str]) -> int:
    contracts_dir = Path(argv[1]) if len(argv) > 1 else ROOT / "contracts"
    files = sorted(contracts_dir.glob("*.odcs.yaml"))
    if not files:
        print(f"error: no *.odcs.yaml files in {contracts_dir}")
        return 2

    odcs = Draft201909Validator(json.loads(ODCS_SCHEMA.read_text()))
    pactline = Draft202012Validator(json.loads(PACTLINE_SCHEMA.read_text()))

    docs: dict[Path, dict[str, Any]] = {}
    for f in files:
        try:
            docs[f] = yaml.safe_load(f.read_text())
        except yaml.YAMLError as exc:
            print(f"error: {f.name}: invalid YAML: {exc}")
            return 2

    known = {
        obj["name"]: {p["name"] for p in obj.get("properties", [])}
        for doc in docs.values()
        for obj in doc.get("schema", [])
    }

    failed = 0
    for f, doc in docs.items():
        problems: list[str] = []
        for e in sorted(odcs.iter_errors(doc), key=lambda e: list(e.absolute_path)):
            problems.append(f"[odcs] {_path(e.absolute_path)}: {e.message}")
        for obj in doc.get("schema", []):
            for i, rule in enumerate(obj.get("quality", [])):
                if rule.get("type") == "custom" and rule.get("engine") == "pactline":
                    for e in pactline.iter_errors(rule.get("implementation")):
                        problems.append(
                            f"[pactline] {obj['name']}/quality/{i}/implementation/"
                            f"{_path(e.absolute_path)}: {e.message}"
                        )
        problems.extend(f"[lint] {p}" for p in semantic_lint(doc, known))
        problems = list(
            dict.fromkeys(problems)
        )  # the ODCS schema can report one error via two allOf branches

        n_rules = sum(len(o.get("quality", [])) for o in doc.get("schema", []))
        n_cols = sum(len(o.get("properties", [])) for o in doc.get("schema", []))
        if problems:
            failed += 1
            print(f"FAIL  {f.name}")
            for p in problems:
                print(f"      {p}")
        else:
            print(
                f"PASS  {f.name}  ({doc['apiVersion']}, v{doc['version']}, "
                f"{n_cols} columns, {n_rules} explicit rules)"
            )

    print(f"\n{len(files) - failed} passed, {failed} failed, {len(files)} total")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
