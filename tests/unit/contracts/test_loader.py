"""Loading and validation: T-CON-001 … T-CON-006 (FR-01), plus T-CON-007 (FR-02, file store)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml

from pactline.contracts.loader import (
    MAX_CONTRACT_BYTES,
    ContractError,
    checksum,
    load_contract,
    load_contracts,
    parse_yaml,
    read_yaml,
    validate_document,
    validate_paths,
)
from pactline.contracts.models import SchemaFailureMode, Severity
from pactline.contracts.registry import ContractRegistry, RegistryError
from tests.engine_helpers import contract_doc, make_contract, prop

ROOT = Path(__file__).resolve().parents[3]
CONTRACTS = ROOT / "contracts"


def test_shipped_contracts_load_into_models() -> None:  # T-CON-001
    loaded = load_contracts(CONTRACTS)
    assert set(loaded) == {"engine_telemetry", "asset_registry", "work_orders", "weather_hourly"}
    tel = loaded["engine_telemetry"]
    obj = tel.object()
    assert tel.version == "2.1.0" and obj.primary_key == ("engine_serial", "cycle")
    assert obj.get_property("t2_fan_inlet_temp_r").varying_by_design is False
    assert tel.schema_failure_mode is SchemaFailureMode.BLOCK_BATCH
    assert {r.id for r in obj.quality if r.is_pactline} >= {"tel_cycle_monotonic", "tel_stuck_sensor"}
    assert len(tel.checksum) == 64


def _doc() -> dict[str, Any]:
    return contract_doc([prop("id", "VARCHAR", required=True)])


def test_unknown_property_field_reports_path() -> None:  # T-CON-002
    doc = _doc()
    doc["schema"][0]["properties"][0]["colour"] = "red"
    report = validate_document(doc)
    assert not report.ok
    assert any(p.startswith("[odcs] schema/0/properties/0") for p in report.problems), report.problems


def test_unsupported_api_version() -> None:  # T-CON-003
    doc = _doc()
    doc["apiVersion"] = "v3.0.0"
    problems = validate_document(doc).problems
    assert any("not supported" in p for p in problems), problems


def test_bad_extension_rule() -> None:  # T-CON-004
    doc = contract_doc(
        [prop("x")], [{"id": "r", "type": "custom", "engine": "pactline", "severity": "error",
                       "implementation": {"ruleType": "teleport", "column": "x"}}]
    )  # fmt: skip
    assert any(p.startswith("[pactline]") for p in validate_document(doc).problems)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda d: d["schema"][0]["properties"].append(prop("Bad-Name")), "not a safe identifier"),
        (lambda d: d["schema"][0].__setitem__("name", "bad name"), "not a safe identifier"),
        (lambda d: d["schema"][0]["properties"].append(prop("p", "VARCHAR", logicalTypeOptions={"pattern": "("})), "does not compile"),
        (lambda d: d["schema"][0]["properties"].append({"name": "m", "logicalType": "string", "physicalType": "MAP(VARCHAR, INT)"}), "unsupported physical type"),
        (lambda d: d["schema"][0].__setitem__("quality", [{"id": "q", "type": "library", "metric": "rowCount", "severity": "error"}]), "[odcs] schema/0/quality/0"),
        (lambda d: d["schema"][0].__setitem__("quality", [{"id": "q", "type": "library", "metric": "freshness", "mustBe": 1, "severity": "error"}]), "'freshness' is not one of"),
        (lambda d: d.__setitem__("customProperties", [{"property": "schemaFailureMode", "value": "ignore"}]), "schemaFailureMode"),
        (lambda d: d["schema"][0]["properties"].append(prop("p", relationships=[{"to": "nowhere.col"}])), "not found in any contract"),
    ],
)  # fmt: skip
def test_semantic_lint(mutate: Any, message: str) -> None:  # T-CON-005
    doc = _doc()
    mutate(doc)
    problems = validate_document(doc).problems
    assert any(message in p for p in problems), problems


def test_python_tags_are_not_executed(tmp_path: Path) -> None:  # T-CON-006
    with pytest.raises(ContractError, match="invalid YAML"):
        parse_yaml("apiVersion: !!python/object/apply:os.system ['echo pwned']\n")


def test_malformed_and_oversized(tmp_path: Path) -> None:  # T-CON-006
    with pytest.raises(ContractError, match="invalid YAML"):
        parse_yaml("a: [unclosed\n")
    with pytest.raises(ContractError, match="mapping"):
        parse_yaml("- just\n- a list\n")
    big = tmp_path / "big.odcs.yaml"
    big.write_text("# " + "x" * MAX_CONTRACT_BYTES)
    with pytest.raises(ContractError, match="larger than"):
        load_contract(big)
    reports = validate_paths([big])
    assert reports[0].io_error
    with pytest.raises(ContractError, match="cannot read"):
        load_contract(tmp_path / "missing.odcs.yaml")


def test_checksum_ignores_formatting(tmp_path: Path) -> None:  # T-CON-007
    doc = _doc()
    a = tmp_path / "a.odcs.yaml"
    b = tmp_path / "b.odcs.yaml"
    a.write_text(yaml.safe_dump(doc, sort_keys=True))
    b.write_text("# comment\n" + yaml.safe_dump(doc, sort_keys=False, indent=4))
    assert load_contract(a).checksum == load_contract(b).checksum == checksum(doc)
    changed = copy.deepcopy(doc)
    changed["schema"][0]["properties"][0]["required"] = False
    assert checksum(changed) != checksum(doc)


def test_registry_versions_are_immutable(tmp_path: Path) -> None:  # T-CON-007 (file store)
    reg = ContractRegistry(tmp_path)
    v1 = make_contract(_doc())
    first = reg.register(v1)
    assert first.created and reg.register(v1).created is False  # idempotent
    tampered = copy.deepcopy(_doc())
    tampered["schema"][0]["properties"][0]["required"] = False
    with pytest.raises(RegistryError, match="immutable"):
        reg.register(make_contract(tampered))
    older = contract_doc([prop("id", "VARCHAR")], version="0.9.0")
    with pytest.raises(RegistryError, match="not newer"):
        reg.register(make_contract(older))
    v2 = contract_doc([prop("id", "VARCHAR")], version="1.1.0")
    reg.register(make_contract(v2))
    assert reg.versions("test-t") == ["1.0.0", "1.1.0"]
    assert reg.get("test-t", "1.0.0").checksum == v1.checksum
    with pytest.raises(RegistryError, match="not registered"):
        reg.get("test-t", "9.9.9")
    with pytest.raises(RegistryError, match=r"MAJOR\.MINOR\.PATCH"):
        reg.register(make_contract(contract_doc([prop("id", "VARCHAR")], version="2.0")))


def test_registry_detects_tampering(tmp_path: Path) -> None:
    reg = ContractRegistry(tmp_path)
    reg.register(make_contract(_doc()))
    stored = tmp_path / "test-t" / "1.0.0.json"
    stored.write_text(stored.read_text().replace('"required": true', '"required": false'))
    with pytest.raises(RegistryError, match="checksum"):
        reg.get("test-t", "1.0.0")
    with pytest.raises(RegistryError, match="registry key"):
        reg.versions("../escape")


def test_severity_defaults() -> None:
    c = make_contract(_doc())
    assert c.object().get_property("id").severity is Severity.ERROR
    with pytest.raises(KeyError):
        c.object("nope")
    with pytest.raises(KeyError):
        c.object().get_property("nope")


def test_packaged_schemas_match_repo_copies() -> None:
    pkg = ROOT / "src" / "pactline" / "contracts" / "schemas"
    assert (pkg / "odcs-json-schema-v3.2.0.json").read_bytes() == (
        ROOT / "schemas/odcs/odcs-json-schema-v3.2.0.json"
    ).read_bytes()
    assert (pkg / "pactline-rule-v1.schema.json").read_bytes() == (
        ROOT / "schemas/pactline/pactline-rule-v1.schema.json"
    ).read_bytes()


def _alias_bomb(levels: int = 9) -> str:
    lines = ['a0: &a0 ["x","x","x","x","x","x","x","x","x","x"]']
    lines += [f"a{i}: &a{i} [" + ",".join([f"*a{i - 1}"] * 10) + "]" for i in range(1, levels)]
    return "\n".join(lines) + f"\nbomb: *a{levels - 1}\n"


def test_yaml_aliases_are_refused_so_a_tiny_document_cannot_expand(tmp_path: Path) -> None:
    """D-049: ~500 bytes of nested aliases would expand to 10^9 values."""
    bomb = _alias_bomb()
    assert len(bomb) < 600
    with pytest.raises(ContractError, match="aliases"):
        parse_yaml(bomb)
    (tmp_path / "bomb.odcs.yaml").write_text(bomb)
    with pytest.raises(ContractError, match="aliases"):
        read_yaml(tmp_path / "bomb.odcs.yaml")


def test_an_anchor_without_an_alias_still_parses() -> None:
    assert parse_yaml("a: &x 1\nb: 2\n") == {"a": 1, "b": 2}


def test_a_deeply_nested_document_is_invalid_yaml_not_a_crash() -> None:
    """D-050: about 10 KB of nested brackets overflowed the parser's recursion (an API 500)."""
    with pytest.raises(ContractError, match="nested too deeply"):
        parse_yaml("a: " + "[" * 5000 + "]" * 5000)
