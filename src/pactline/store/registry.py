"""Contract registry in the metadata store (FR-02, FR-04).

`publish` registers one contract version with its YAML, checksum, data product, compiled rules
and the classified diff from the previous version:

* the same id and version with the same checksum is a no-op; with another checksum it is refused
  (T-CON-008), and the database trigger keeps an active version from being edited in place;
* a new version must be greater than every registered one, and a breaking change needs a major
  bump (the same rule as the CI gate);
* publishing an active version deprecates the earlier active ones.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from pactline.contracts.diff import diff_contracts
from pactline.contracts.loader import ContractError, known_objects, safe_yaml, validate_document
from pactline.contracts.models import Contract
from pactline.contracts.registry import RegistryError, parse_semver
from pactline.engine.rules import CompileContext, compile_implicit
from pactline.engine.sql import Params
from pactline.store.models import Contract as ContractRow
from pactline.store.models import ContractChange, ContractRule, DataProduct


@dataclass(frozen=True)
class Published:
    contract_id: int
    odcs_id: str
    version: str
    checksum: str
    created: bool  # False: this exact version was already registered
    verdict: str | None = None  # diff from the previous version: breaking | non-breaking | no changes
    rules: int = 0


def rule_rows(contract: Contract) -> list[dict[str, Any]]:
    """Every rule the engine evaluates for the contract, keyed as in check results."""
    out: list[dict[str, Any]] = []
    for obj in contract.objects:
        targets = {t.partition(".")[0] for p in obj.properties for t in p.relationships}
        ctx = CompileContext(obj, Params(), existing_silver=targets | {obj.name})
        for r in compile_implicit(ctx):
            column = r.key.split(":", 1)[0].split(".", 1)[1] if "." in r.key.split(":", 1)[0] else None
            out.append({"rule_key": r.key, "object_name": obj.name, "column_name": column, "rule_type": r.kind,
                        "severity": r.severity.value, "dimension": None, "params": None})  # fmt: skip
        for q in obj.quality:
            impl = dict(q.implementation or {})
            kind = str(impl.get("ruleType") or q.metric or q.type)
            params = {"implementation": impl} if impl else dict(q.raw)
            out.append({"rule_key": q.id, "object_name": obj.name, "column_name": impl.get("column"),
                        "rule_type": kind, "severity": q.severity.value, "dimension": q.dimension,
                        "params": _jsonable(params)})  # fmt: skip
    return out


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(v) for v in value]
    if value is None or isinstance(value, bool | int | float | str):
        return value
    return str(value)


def load_yaml(text: str, source: str = "request") -> dict[str, Any]:
    try:
        doc = safe_yaml(text)  # no aliases (D-049)
    except yaml.YAMLError as exc:
        raise ContractError(source, [f"not valid YAML: {exc}"]) from exc
    if not isinstance(doc, dict):
        raise ContractError(source, ["a contract is a YAML mapping"])
    return doc


def registered_known(s: Session, *docs: dict[str, Any]) -> dict[str, set[str]]:
    """Objects and columns of every registered contract (plus `docs`), for relationship checks."""
    stored = [load_yaml(t) for t in s.scalars(select(ContractRow.yaml))]
    return known_objects([*stored, *docs])


def parse_yaml(text: str, source: str = "request", known: dict[str, set[str]] | None = None) -> Contract:
    """A contract from YAML text, validated like a file (raises ContractError)."""
    doc = load_yaml(text, source)
    report = validate_document(doc, source, known)
    if report.contract is None:
        raise ContractError(source, report.problems)
    return report.contract


def stored_contract(s: Session, row: ContractRow) -> Contract:
    return parse_yaml(row.yaml, f"registry:{row.odcs_id}@{row.version}", registered_known(s))


def _product(s: Session, contract: Contract, at: datetime) -> DataProduct:
    raw = contract.raw
    name = str(raw.get("dataProduct") or contract.id)
    product = s.scalar(select(DataProduct).where(DataProduct.name == name))
    team = raw.get("team")
    owner = str(team.get("name")) if isinstance(team, dict) and team.get("name") else None
    desc = raw.get("description")
    purpose = str(desc.get("purpose")).strip() if isinstance(desc, dict) and desc.get("purpose") else None
    if product is None:
        product = DataProduct(name=name, created_at=at)
        s.add(product)
    product.domain = str(raw["domain"]) if raw.get("domain") else product.domain
    product.owner = owner or product.owner
    product.description = purpose or product.description
    s.flush()
    return product


def publish(
    s: Session,
    contract: Contract,
    text: str,
    *,
    created_by: str | None = None,
    source_ref: str | None = None,
) -> Published:
    parse_semver(contract.version)
    if contract.status == "draft":  # FR-04: a draft is never registered, let alone activated
        raise RegistryError(
            f"{contract.id} {contract.version} has status draft: review it and set its status before publishing"
        )
    at = datetime.now(UTC)
    versions = s.scalars(select(ContractRow).where(ContractRow.odcs_id == contract.id)).all()
    same = next((v for v in versions if v.version == contract.version), None)
    if same is not None:
        if same.checksum != contract.checksum:
            raise RegistryError(
                f"{contract.id} {contract.version} is already registered with different content; "
                "publish a new version instead"
            )
        return Published(same.id, same.odcs_id, same.version, same.checksum, created=False)
    latest = max(versions, key=lambda v: parse_semver(v.version), default=None)
    report = None
    if latest is not None:
        if parse_semver(contract.version) <= parse_semver(latest.version):
            raise RegistryError(
                f"{contract.id} {contract.version} must be greater than the latest version {latest.version}"
            )
        report = diff_contracts(stored_contract(s, latest), contract)
        if report.version_problem:
            raise RegistryError(f"{contract.id}: {report.version_problem}")
    product = _product(s, contract, at)
    if contract.status == "active":
        for v in versions:
            if v.status == "active":
                v.status = "deprecated"
    row = ContractRow(
        data_product_id=product.id, odcs_id=contract.id, version=contract.version, status=contract.status,
        yaml=text, checksum=contract.checksum, created_at=at, created_by=created_by,
    )  # fmt: skip
    s.add(row)
    s.flush()
    rules = rule_rows(contract)
    s.add_all(ContractRule(contract_id=row.id, **r) for r in rules)
    if latest is not None and report is not None:
        s.add(
            ContractChange(
                contract_id=row.id, from_version=latest.version, to_version=contract.version,
                classification="breaking" if report.breaking else "non_breaking",
                diff={"verdict": report.verdict,
                      "changes": [{"bc": c.bc, "path": c.path, "message": c.message, "label": c.label}
                                  for c in report.changes]},
                source_ref=source_ref, created_at=at,
            )
        )  # fmt: skip
    s.flush()
    return Published(row.id, row.odcs_id, row.version, row.checksum, True,
                     report.verdict if report else None, len(rules))  # fmt: skip
