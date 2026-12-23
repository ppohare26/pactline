"""Load and validate ODCS contracts (FR-01).

Three layers, reported separately and all collected before failing:

1. `odcs`: the official ODCS v3.2.0 JSON Schema.
2. `pactline`: each `type: custom, engine: pactline` rule's `implementation` against the
   Pactline extension schema.
3. `lint`: semantic checks (see `pactline.contracts.lint`).

YAML is read with the safe loader only, so tags such as `!!python/object` are rejected, and files
over `MAX_CONTRACT_BYTES` are refused before parsing (T-CON-006).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft201909Validator, Draft202012Validator

from pactline.contracts.lint import semantic_lint
from pactline.contracts.models import Contract

MAX_CONTRACT_BYTES = 1024 * 1024
CONTRACT_GLOB = "*.odcs.yaml"
GOLD_CONTRACTS = "gold"  # subfolder of the contracts folder: consumer contracts on gold tables


class ContractError(Exception):
    """A contract could not be read or is invalid. `problems` lists every finding."""

    def __init__(self, source: str, problems: list[str]) -> None:
        self.source = source
        self.problems = problems
        super().__init__(f"{source}: " + "; ".join(problems))


@dataclass
class ValidationReport:
    source: str
    problems: list[str] = field(default_factory=list)
    contract: Contract | None = None
    io_error: bool = False  # unreadable, oversized or malformed file (exit code 2, not 1)

    @property
    def ok(self) -> bool:
        return not self.problems and self.contract is not None


@cache
def _validators() -> tuple[Draft201909Validator, Draft202012Validator]:
    base = resources.files("pactline.contracts") / "schemas"
    odcs = json.loads((base / "odcs-json-schema-v3.2.0.json").read_text(encoding="utf-8"))
    ext = json.loads((base / "pactline-rule-v1.schema.json").read_text(encoding="utf-8"))
    return Draft201909Validator(odcs), Draft202012Validator(ext)


def _path(parts: Iterable[Any]) -> str:
    return "/".join(str(p) for p in parts) or "<root>"


def checksum(doc: Mapping[str, Any]) -> str:
    """SHA-256 of the canonical JSON form: stable across key order, comments and whitespace."""
    canonical = json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class _NoAliasLoader(yaml.SafeLoader):
    """`yaml.SafeLoader` without aliases. An alias (`*name`) re-uses a node, so a few hundred bytes
    of nested aliases expand into billions of values ("billion laughs") once anything walks the
    document: a public read-only route could be made to spin and exhaust memory (D-049). Contracts
    never need aliases."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.AliasEvent):
            mark = self.peek_event().start_mark  # type: ignore[no-untyped-call]
            raise yaml.composer.ComposerError(
                None, None, "aliases (*name) are not allowed in a contract", mark
            )
        return super().compose_node(parent, index)


def safe_yaml(text: str) -> Any:
    """Parse YAML with the safe loader and no aliases (D-049). Raises yaml.YAMLError, also for a
    document nested too deeply for the parser's recursion (D-050)."""
    try:
        return yaml.load(text, Loader=_NoAliasLoader)  # noqa: S506  # nosec B506 - a SafeLoader subclass
    except RecursionError as exc:
        raise yaml.YAMLError("the document is nested too deeply") from exc


def parse_yaml(text: str, source: str = "<string>") -> dict[str, Any]:
    """Parse contract YAML safely. Raises ContractError on size, syntax or shape problems."""
    if len(text.encode("utf-8")) > MAX_CONTRACT_BYTES:
        raise ContractError(source, [f"file is larger than {MAX_CONTRACT_BYTES} bytes"])
    try:
        doc = safe_yaml(text)
    except yaml.YAMLError as exc:
        raise ContractError(source, [f"invalid YAML: {exc}"]) from exc
    if not isinstance(doc, dict):
        raise ContractError(source, ["top level must be a mapping"])
    return doc


def read_yaml(path: Path) -> dict[str, Any]:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ContractError(str(path), [f"cannot read file: {exc.strerror}"]) from exc
    if size > MAX_CONTRACT_BYTES:
        raise ContractError(str(path), [f"file is larger than {MAX_CONTRACT_BYTES} bytes"])
    return parse_yaml(path.read_text(encoding="utf-8"), str(path))


def known_objects(docs: Iterable[Mapping[str, Any]]) -> dict[str, set[str]]:
    """Object name -> declared columns, across documents (for relationship checks)."""
    known: dict[str, set[str]] = {}
    for doc in docs:
        for obj in doc.get("schema", []) or []:
            if isinstance(obj, dict) and "name" in obj:
                known.setdefault(obj["name"], set()).update(
                    p["name"] for p in obj.get("properties", []) if isinstance(p, dict) and "name" in p
                )
    return known


def validate_document(
    doc: dict[str, Any],
    source: str = "<string>",
    known: Mapping[str, set[str]] | None = None,
    path: Path | None = None,
) -> ValidationReport:
    """Run all three validation layers. `known` defaults to this document's own objects."""
    odcs, ext = _validators()
    problems = [f"[odcs] {_path(e.absolute_path)}: {e.message}" for e in odcs.iter_errors(doc)]
    for obj in doc.get("schema", []) or []:
        if not isinstance(obj, dict):
            continue
        for i, rule in enumerate(obj.get("quality", []) or []):
            if isinstance(rule, dict) and rule.get("type") == "custom" and rule.get("engine") == "pactline":
                for e in ext.iter_errors(rule.get("implementation")):
                    problems.append(
                        f"[pactline] {obj.get('name')}/quality/{i}/implementation/"
                        f"{_path(e.absolute_path)}: {e.message}"
                    )
    problems = list(dict.fromkeys(problems))  # ODCS can report one error through two allOf branches
    if problems:
        return ValidationReport(source, problems)

    lint = semantic_lint(doc, known if known is not None else known_objects([doc]))
    if lint:
        return ValidationReport(source, [f"[lint] {p}" for p in lint])
    return ValidationReport(source, [], Contract.from_raw(doc, checksum(doc), path))


def load_contract(path: Path, known: Mapping[str, set[str]] | None = None) -> Contract:
    """Load one contract file; raise ContractError listing every problem."""
    doc = read_yaml(path)
    report = validate_document(doc, str(path), known, path)
    if report.contract is None:
        raise ContractError(str(path), report.problems)
    return report.contract


def read_documents(paths: Iterable[Path]) -> tuple[dict[Path, dict[str, Any]], list[ValidationReport]]:
    """Read contract files (directories are expanded to `*.odcs.yaml`). Returns the documents read
    and a report for each file that could not be read."""
    files: list[Path] = []
    for p in paths:
        files.extend(sorted(p.glob(CONTRACT_GLOB)) if p.is_dir() else [p])
    docs: dict[Path, dict[str, Any]] = {}
    unreadable: list[ValidationReport] = []
    for f in files:
        try:
            docs[f] = read_yaml(f)
        except ContractError as exc:
            unreadable.append(ValidationReport(str(f), exc.problems, io_error=True))
    return docs, unreadable


def validate_paths(paths: Iterable[Path]) -> list[ValidationReport]:
    """Validate files (directories are expanded to `*.odcs.yaml`), resolving relationships across
    all of them. Unreadable files produce a report with the read error."""
    docs, reports = read_documents(paths)
    known = known_objects(docs.values())
    reports.extend(validate_document(doc, str(f), known, f) for f, doc in docs.items())
    return sorted(reports, key=lambda r: r.source)


def load_contracts(directory: Path) -> dict[str, Contract]:
    """Load every contract in a directory, keyed by object name. Raises on the first invalid file."""
    out: dict[str, Contract] = {}
    for report in validate_paths([directory]):
        if report.contract is None:
            raise ContractError(report.source, report.problems)
        for obj in report.contract.objects:
            out[obj.name] = report.contract
    return out
