"""Stage 1 design checks as regression tests (T-CON-001…005, T-SEC-001 at lint level).

The scripts are run as subprocesses so their exit codes (0 ok / 1 violations / 2 error) are tested too.
"""

from __future__ import annotations

import copy
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
VALIDATE = ROOT / "scripts" / "validate_contracts.py"
TRACE = ROOT / "scripts" / "check_traceability.py"
TELEMETRY = ROOT / "contracts" / "engine_telemetry.odcs.yaml"
REGISTRY = ROOT / "contracts" / "asset_registry.odcs.yaml"


def run(script: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *args], capture_output=True, text=True, check=False, timeout=60
    )


def test_shipped_contracts_are_valid() -> None:  # T-CON-001
    result = run(VALIDATE)
    assert result.returncode == 0, result.stdout
    assert "4 passed, 0 failed" in result.stdout


def test_every_requirement_traces_to_a_test() -> None:
    result = run(TRACE)
    assert result.returncode == 0, result.stdout


def test_empty_directory_is_a_usage_error(tmp_path: Path) -> None:
    assert run(VALIDATE, str(tmp_path)).returncode == 2


def test_malformed_yaml_is_a_usage_error(tmp_path: Path) -> None:
    (tmp_path / "bad.odcs.yaml").write_text("apiVersion: [unclosed\n")
    assert run(VALIDATE, str(tmp_path)).returncode == 2


Doc = dict[str, Any]


def _quality(d: Doc) -> list[Doc]:
    rules: list[Doc] = d["schema"][0]["quality"]
    return rules


def _props(d: Doc) -> list[Doc]:
    props: list[Doc] = d["schema"][0]["properties"]
    return props


def _rule(d: Doc, rule_id: str) -> Doc:
    return next(r for r in _quality(d) if r["id"] == rule_id)


MUTATIONS: list[tuple[str, Callable[[Doc], None], str]] = [
    ("bad_api_version", lambda d: d.update(apiVersion="v9.9.9"), "apiVersion"),
    ("unknown_property_field", lambda d: _props(d)[0].update(nullable=True), "'nullable' was unexpected"),
    ("missing_id", lambda d: d.pop("id"), "'id' is a required property"),
    ("bad_logical_type", lambda d: _props(d)[1].update(logicalType="int"), "'int' is not one of"),
    (
        "unknown_rule_type",
        lambda d: _rule(d, "tel_cycle_monotonic")["implementation"].update(ruleType="bogus"),
        "[pactline]",
    ),
    (
        "stuck_rule_on_constant_channel",
        lambda d: _rule(d, "tel_stuck_sensor")["implementation"]["columns"].append("t2_fan_inlet_temp_r"),
        "not declared varyingByDesign=true",
    ),
    (
        "unknown_column",
        lambda d: _rule(d, "tel_cycle_monotonic")["implementation"].update(column="cylce"),
        "'cylce' is not a declared property",
    ),
    (
        "fk_to_missing_column",
        lambda d: _props(d)[0]["relationships"][0].update(to="asset_registry.serial_no"),
        "not found in any contract",
    ),
    (
        "duplicate_rule_id",
        lambda d: _rule(d, "tel_cycle_gap").update(id="tel_cycle_monotonic"),
        "duplicate rule id",
    ),
    (
        "sql_injection_in_identifier",  # T-SEC-001 (lint level)
        lambda d: _rule(d, "tel_cycle_monotonic")["implementation"].update(column="cycle; DROP TABLE x"),
        "[pactline] engine_telemetry/quality/",  # rejected by the extension schema's identifier pattern
    ),
    (
        "severity_outside_vocabulary",
        lambda d: _rule(d, "tel_cycle_gap").update(severity="fatal"),
        "severity must be error, warning or info",
    ),
]


@pytest.mark.parametrize(("name", "mutate", "expected"), MUTATIONS, ids=[m[0] for m in MUTATIONS])
def test_validator_rejects_broken_contract(
    tmp_path: Path, name: str, mutate: Callable[[Doc], None], expected: str
) -> None:
    doc = copy.deepcopy(yaml.safe_load(TELEMETRY.read_text()))
    mutate(doc)
    (tmp_path / "engine_telemetry.odcs.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
    (tmp_path / "asset_registry.odcs.yaml").write_text(REGISTRY.read_text())

    result = run(VALIDATE, str(tmp_path))

    assert result.returncode == 1, result.stdout
    assert "FAIL  engine_telemetry.odcs.yaml" in result.stdout
    assert expected in result.stdout
