"""Breaking-change classification: T-DIFF-001 … T-DIFF-017 (FR-03), one test per BC rule."""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

import pytest

from pactline.contracts.diff import diff_contracts
from tests.engine_helpers import contract_doc, make_contract, prop

Doc = dict[str, Any]


def base() -> Doc:
    return contract_doc(
        [
            prop("id", "VARCHAR", required=True, primaryKey=True, primaryKeyPosition=1, description="key"),
            prop("n", "INTEGER", logicalTypeOptions={"minimum": 0, "maximum": 10}),
            prop("s", "VARCHAR", enum=[{"value": "a"}, {"value": "b"}], logicalTypeOptions={"pattern": "^[ab]$", "maxLength": 5}),
            prop("x", "DOUBLE"),
        ],
        [
            {"id": "vol", "type": "library", "metric": "rowCount", "mustBeBetween": [10, 100], "severity": "error"},
            {"id": "w", "type": "sql", "query": "SELECT count(*) FROM ${object}", "mustBe": 0, "severity": "warning"},
            {"id": "e", "type": "sql", "query": "SELECT count(*) FROM ${object} WHERE x < 0", "mustBe": 0, "severity": "error"},
        ],
        sla=[{"id": "fresh", "property": "latency", "value": 2, "unit": "h", "element": "t.x"}],
    )  # fmt: skip


def P(d: Doc, name: str) -> Doc:
    return next(p for p in d["schema"][0]["properties"] if p["name"] == name)


def R(d: Doc, rid: str) -> Doc:
    return next(r for r in d["schema"][0]["quality"] if r["id"] == rid)


CASES: list[tuple[str, str, bool, Callable[[Doc], Any]]] = [
    ("T-DIFF-001", "BC-01", True, lambda d: d["schema"][0]["properties"].remove(P(d, "x"))),
    ("T-DIFF-002", "BC-02", True, lambda d: P(d, "x").update(name="x2")),
    ("T-DIFF-003", "BC-03", True, lambda d: P(d, "x").update(physicalType="INTEGER", logicalType="integer")),
    ("T-DIFF-004", "BC-04", True, lambda d: P(d, "x").update(required=True)),
    ("T-DIFF-005", "BC-05", True, lambda d: P(d, "s")["enum"].pop()),
    ("T-DIFF-006a", "BC-06", True, lambda d: P(d, "n")["logicalTypeOptions"].update(maximum=9)),
    ("T-DIFF-006b", "BC-06", True, lambda d: P(d, "s")["logicalTypeOptions"].update(pattern="^a$")),
    ("T-DIFF-006c", "BC-06", True, lambda d: P(d, "n")["logicalTypeOptions"].update(exclusiveMinimum=0) or P(d, "n")["logicalTypeOptions"].pop("minimum")),
    ("T-DIFF-006d", "BC-06", True, lambda d: P(d, "s")["logicalTypeOptions"].update(maxLength=3)),
    ("T-DIFF-007a", "BC-07", True, lambda d: d["slaProperties"][0].update(value=1)),
    ("T-DIFF-007b", "BC-07", True, lambda d: R(d, "vol").update(mustBeBetween=[20, 100])),
    ("T-DIFF-008a", "BC-08", True, lambda d: d["schema"][0]["quality"].append({"id": "new", "type": "sql", "query": "SELECT 0", "mustBe": 0, "severity": "error"})),
    ("T-DIFF-008b", "BC-08", True, lambda d: R(d, "w").update(severity="error")),
    ("T-DIFF-008c", "BC-08", True, lambda d: R(d, "e").update(query="SELECT count(*) FROM ${object} WHERE x < 1")),
    ("T-DIFF-009", "BC-09", True, lambda d: P(d, "n").update(primaryKey=True, primaryKeyPosition=2)),
    ("T-DIFF-010", "BC-10", False, lambda d: d["schema"][0]["properties"].append(prop("y"))),
    ("T-DIFF-011", "BC-11", False, lambda d: P(d, "n").update(physicalType="DOUBLE", logicalType="number")),
    ("T-DIFF-012", "BC-12", False, lambda d: P(d, "id").update(required=False)),
    ("T-DIFF-013", "BC-13", False, lambda d: P(d, "s")["enum"].append({"value": "c"})),
    ("T-DIFF-014a", "BC-14", False, lambda d: P(d, "n")["logicalTypeOptions"].update(maximum=20)),
    ("T-DIFF-014b", "BC-14", False, lambda d: d["slaProperties"][0].update(value=1, unit="d")),
    ("T-DIFF-014c", "BC-14", False, lambda d: R(d, "vol").update(mustBeBetween=[5, 200])),
    ("T-DIFF-014d", "BC-14", False, lambda d: P(d, "s")["logicalTypeOptions"].pop("pattern")),
    ("T-DIFF-014e", "BC-14", False, lambda d: d["schema"][0]["quality"].remove(R(d, "e"))),
    ("T-DIFF-015a", "BC-15", False, lambda d: d["schema"][0]["quality"].append({"id": "w2", "type": "sql", "query": "SELECT 0", "mustBe": 0, "severity": "warning"})),
    ("T-DIFF-015b", "BC-15", False, lambda d: R(d, "w").update(mustBe=5)),
    ("T-DIFF-016a", "BC-16", False, lambda d: P(d, "id").update(description="changed")),
    ("T-DIFF-016b", "BC-16", False, lambda d: d.update(tags=["new"])),
    ("T-DIFF-016c", "BC-16", False, lambda d: R(d, "e").update(description="explains")),
    ("BC-17", "BC-17", True, lambda d: d["schema"][0]["properties"].append(prop("z", required=True))),
]  # fmt: skip


@pytest.mark.parametrize(("test_id", "bc", "breaking", "mutate"), CASES, ids=[c[0] for c in CASES])
def test_each_change_class(test_id: str, bc: str, breaking: bool, mutate: Callable[[Doc], Any]) -> None:
    old = base()
    new = copy.deepcopy(old)
    mutate(new)
    new["version"] = "2.0.0" if breaking else "1.1.0"
    report = diff_contracts(make_contract(old), make_contract(new))
    assert [c.bc for c in report.changes] == [bc], [(c.bc, c.message) for c in report.changes]
    assert report.breaking is breaking
    assert report.version_problem is None


def test_warnings_flag_consumer_impact() -> None:  # BC-11 to BC-13 are non-breaking with a warning
    for case in ("T-DIFF-011", "T-DIFF-012", "T-DIFF-013"):
        _, _, _, mutate = next(c for c in CASES if c[0] == case)
        new = copy.deepcopy(base())
        mutate(new)
        new["version"] = "1.1.0"
        (change,) = diff_contracts(make_contract(base()), make_contract(new)).changes
        assert change.warning and change.label == "non-breaking (warning)"


def test_several_changes_most_severe_wins() -> None:  # T-DIFF-017
    new = base()
    P(new, "id").update(description="docs")
    new["schema"][0]["properties"].append(prop("y", "VARCHAR"))  # different type, so not a rename
    new["schema"][0]["properties"].remove(P(new, "x"))
    new["version"] = "1.1.0"
    report = diff_contracts(make_contract(base()), make_contract(new))
    assert sorted(c.bc for c in report.changes) == ["BC-01", "BC-10", "BC-16"]
    assert report.verdict == "breaking"
    assert report.version_problem and "major" in report.version_problem


def test_no_changes() -> None:
    report = diff_contracts(make_contract(base()), make_contract(base()))
    assert report.verdict == "no changes" and report.version_problem is None


def test_version_must_increase_for_any_change() -> None:
    new = base()
    new["tags"] = ["x"]
    assert diff_contracts(make_contract(base()), make_contract(new)).version_problem


def test_object_level_changes() -> None:
    old = base()
    new = copy.deepcopy(old)
    new["schema"][0]["name"] = "t_renamed"
    new["version"] = "2.0.0"
    report = diff_contracts(make_contract(old), make_contract(new))
    assert {c.bc for c in report.changes} == {"BC-01", "BC-10"}


def test_schema_failure_mode_change_is_breaking() -> None:
    new = base()
    new["customProperties"] = [{"property": "schemaFailureMode", "value": "quarantineAll"}]
    new["version"] = "2.0.0"
    assert diff_contracts(make_contract(base()), make_contract(new)).breaking


def test_telemetry_v1_to_v2_is_breaking() -> None:
    """The Stage 3 recalibration (D-004 fix, D-006 spike rule, new required column) is a major bump."""
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[3]
    v2 = yaml.safe_load((root / "contracts/engine_telemetry.odcs.yaml").read_text())
    reg = yaml.safe_load((root / "contracts/asset_registry.odcs.yaml").read_text())
    v1 = copy.deepcopy(v2)  # rebuild v1.0.0 as shipped in Stage 1
    v1["version"] = "1.0.0"
    obj = v1["schema"][0]
    obj["properties"] = [p for p in obj["properties"] if p["name"] != "operating_regime"]
    spike = next(r for r in obj["quality"] if r["id"] == "tel_t50_spike")["implementation"]
    spike.update(partitionBy=["engine_serial"], relativeFactor=10, lookbackRows=20)
    cases = next(r for r in obj["quality"] if r["id"] == "tel_t2_regime_range")["implementation"]["cases"]
    cases[2]["minimum"], cases[2]["maximum"], cases[3]["minimum"], cases[3]["maximum"] = 460, 465, 489, 493
    report = diff_contracts(make_contract(v1, [reg]), make_contract(v2, [reg]))
    assert {c.bc for c in report.changes if c.breaking} == {"BC-08", "BC-17"}
    assert report.breaking and report.version_problem is None
