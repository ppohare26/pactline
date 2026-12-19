"""Contract registry in the store (FR-02; T-CON-008) and lineage (FR-18)."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml
from sqlalchemy import select

from pactline.config import Settings
from pactline.contracts.loader import load_contracts
from pactline.contracts.registry import RegistryError
from pactline.store import lineage, registry
from pactline.store.db import session
from pactline.store.models import Contract, ContractChange, ContractRule, DataProduct
from tests.engine_helpers import contract_doc, make_contract, prop

ROOT = Path(__file__).resolve().parents[3]


def _doc(version: str = "1.0.0", maximum: float = 10) -> dict:
    doc = contract_doc(
        [prop("k", "INTEGER", required=True, primaryKey=True, primaryKeyPosition=1),
         prop("v", logicalTypeOptions={"minimum": 0, "maximum": maximum})],
        name="readings", version=version,
    )  # fmt: skip
    doc["domain"] = "engine-health"
    doc["team"] = {"name": "reliability"}
    return doc


def _publish(doc: dict) -> registry.Published:
    with session() as s:
        return registry.publish(s, make_contract(doc), yaml.safe_dump(doc), created_by="test")


def test_publish_registers_the_version_its_rules_and_product() -> None:
    done = _publish(_doc())
    assert done.created and done.verdict is None
    with session() as s:
        row = s.get(Contract, done.contract_id)
        assert row is not None and (row.odcs_id, row.version, row.status) == (
            "test-readings",
            "1.0.0",
            "active",
        )
        keys = set(s.scalars(select(ContractRule.rule_key).where(ContractRule.contract_id == row.id)))
        product = s.get(DataProduct, row.data_product_id)
    assert {"readings.k:required", "readings.v:range"} <= keys
    assert product is not None and (product.domain, product.owner) == ("engine-health", "reliability")


def test_republishing_a_version_with_other_content_is_refused() -> None:  # T-CON-008
    _publish(_doc())
    assert not _publish(_doc()).created  # identical content: a no-op
    with pytest.raises(RegistryError, match="different content"):
        _publish(_doc(maximum=5))


def test_versions_must_increase_and_breaking_needs_a_major_bump() -> None:
    _publish(_doc("1.1.0"))
    with pytest.raises(RegistryError, match="greater than"):
        _publish(_doc("1.0.5"))
    with pytest.raises(RegistryError, match="major"):
        _publish(_doc("1.2.0", maximum=5))  # range tightened: breaking
    done = _publish(_doc("2.0.0", maximum=5))
    assert done.verdict == "breaking"
    with session() as s:
        statuses = dict(s.execute(select(Contract.version, Contract.status)).all())
        [change] = s.scalars(select(ContractChange)).all()
    assert statuses == {"1.1.0": "deprecated", "2.0.0": "active"}
    assert (change.from_version, change.to_version, change.classification) == ("1.1.0", "2.0.0", "breaking")
    assert change.diff["changes"][0]["bc"] == "BC-06"


def test_every_shipped_contract_publishes_with_relationships_resolved() -> None:
    contracts = {c.id: c for c in load_contracts(ROOT / "contracts").values()}
    contracts |= {c.id: c for c in load_contracts(ROOT / "contracts" / "gold").values()}
    with session() as s:
        for c in contracts.values():
            assert c.source is not None
            registry.publish(s, c, c.source.read_text())
    with session() as s:
        fk = s.scalar(select(ContractRule).where(ContractRule.rule_key.like("work_orders.%:fk")))
        assert fk is not None
        bumped = copy.deepcopy(dict(contracts["pactline-work-orders"].raw))
        bumped["version"] = "2.0.1"
        text = yaml.safe_dump(bumped)
        again = registry.publish(s, registry.parse_yaml(text, known=registry.registered_known(s)), text)
    assert again.verdict == "no changes"


def test_lineage_matches_the_dagster_asset_graph() -> None:
    from pactline.pipelines.definitions import build_definitions

    settings = Settings()
    edges = lineage.graph_edges(settings)
    graph = build_definitions(settings).resolve_asset_graph()
    expected = {(p.to_user_string(), k.to_user_string()) for k in graph.get_all_asset_keys()
                for p in graph.get(k).parent_keys}  # fmt: skip
    assert {(e.upstream, e.downstream) for e in edges} == expected
    assert ("silver/asset_registry", "silver/work_orders") in expected
    assert ("gold/fct_flight_cycle", "gold/ml_rul_features") in expected
    with session() as s:
        assert lineage.replace_edges(s, edges) == len(edges)
    with session() as s:
        assert lineage.replace_edges(s, edges) == len(edges)  # a refresh replaces, never duplicates
        down = dict(lineage.walk(s, "landing/engine_telemetry", "downstream"))
        up = dict(lineage.walk(s, "gold/ml_rul_features", "upstream"))
    assert down["gold/ml_rul_features"] == 4 and "silver/engine_telemetry" in up
    with pytest.raises(ValueError, match="direction"), session() as s:
        lineage.walk(s, "x", "sideways")
