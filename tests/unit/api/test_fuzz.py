"""T-API-004: property-based fuzzing of every route from the OpenAPI document (Schemathesis).

Requests are generated from the published schema, with and without the API key, against a store
that holds contracts, runs, incidents, a quarantined batch and lineage. No request may cause a 5xx,
and every response must match the documented schema.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
import schemathesis
from fastapi import FastAPI
from hypothesis import HealthCheck, settings
from schemathesis.checks import positive_data_acceptance

from pactline.api.app import create_app
from pactline.config import Settings
from pactline.pipelines.chaos import ChaosLab
from pactline.store import db
from pactline.store.db import session
from pactline.store.lineage import Edge, replace_edges
from tests.unit.api.conftest import KEY, WRITE, as_yaml, readings
from tests.unit.api.test_chaos_api import FakePipe


@pytest.fixture(scope="module")
def fuzz_app(tmp_path_factory: pytest.TempPathFactory) -> Iterator[FastAPI]:
    from fastapi.testclient import TestClient

    from tests.unit.api.test_api import _check_batch

    root = tmp_path_factory.mktemp("fuzz")
    s = Settings(api_key=KEY, warehouse_path=root / "wh.duckdb",  # type: ignore[arg-type]
                 metadata_url=f"sqlite:///{root / 'metadata.sqlite'}")  # type: ignore[arg-type]  # fmt: skip
    app = create_app(s)
    # Fuzzed chaos jobs must not run the real pipeline (or fetch weather): a stand-in that does nothing.
    app.state.chaos = ChaosLab(s, lambda st, faults: FakePipe(faults, None, False))  # type: ignore[arg-type,return-value]
    with TestClient(app) as c:
        c.post("/api/v1/contracts", json={"yaml": as_yaml(readings())}, headers=WRITE)
    _check_batch(s, "B1", "(1, 1.0), (2, 99.0)")
    with session(s) as ses:
        replace_edges(ses, [Edge("bronze/readings", "silver/readings", "dagster")])
    yield app
    db.dispose_all()


schema = schemathesis.pytest.from_fixture("api_schema")


@pytest.fixture(scope="module")
def api_schema(fuzz_app: FastAPI) -> schemathesis.schemas.BaseSchema:
    return schemathesis.openapi.from_asgi("/api/v1/openapi.json", fuzz_app)


@schema.parametrize()
@settings(max_examples=25, deadline=None, suppress_health_check=list(HealthCheck))
def test_no_route_fails_on_any_input(case: schemathesis.Case) -> None:
    # Contract YAML is validated beyond what OpenAPI can say (a schema-valid string may not be a
    # contract): 422 there is correct, so the positive-acceptance check is left out.
    case.call_and_validate(
        headers=WRITE if case.method != "GET" else None, excluded_checks=[positive_data_acceptance]
    )


def test_the_fuzz_store_is_not_the_test_store(fuzz_app: FastAPI, tmp_path: Path) -> None:
    assert "fuzz" in str(fuzz_app.state.settings.metadata_url.get_secret_value())
