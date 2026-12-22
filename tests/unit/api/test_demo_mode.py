"""T-API-005: in demo mode the write routes are not mounted (FR-22, FR-23)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from pactline.api.app import create_app
from pactline.config import Environment, Settings
from tests.unit.api.conftest import WRITE, as_yaml, readings

V1 = "/api/v1"
WRITES = [
    ("POST", "/contracts"),
    ("POST", "/quarantine/{id}/replay"),
    ("POST", "/quarantine/{id}/discard"),
    ("PATCH", "/incidents/{id}"),
    ("POST", "/incidents/{id}/summary"),
    ("POST", "/chaos/{id}"),
]


@pytest.fixture
def demo(settings: Settings) -> Settings:
    return settings.model_copy(update={"env": Environment.DEMO})


@pytest.fixture
def demo_client(demo: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(demo), raise_server_exceptions=False) as c:
        yield c


def _writes(spec: dict[str, object]) -> set[tuple[str, str]]:
    paths = spec["paths"]
    assert isinstance(paths, dict)
    return {
        (m.upper(), p.removeprefix(V1).replace("{batch_id}", "{id}").replace("{incident_id}", "{id}")
         .replace("{scenario}", "{id}"))
        for p, ops in paths.items() for m in ops if m in {"post", "put", "patch", "delete"}
    }  # fmt: skip


@pytest.mark.parametrize(("method", "path"), WRITES)
def test_write_routes_answer_404_even_with_the_key(demo_client: TestClient, method: str, path: str) -> None:
    r = demo_client.request(method, V1 + path.replace("{id}", "x"), headers=WRITE, json={})
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"


def test_write_routes_are_absent_from_openapi(demo_client: TestClient, settings: Settings) -> None:
    writes = _writes(demo_client.get(f"{V1}/openapi.json").json())
    assert writes == {("POST", "/contracts/validate"), ("POST", "/contracts/diff")}  # read-only checks stay
    with TestClient(create_app(settings)) as local:
        assert _writes(local.get(f"{V1}/openapi.json").json()) >= set(WRITES)  # the local app keeps them all


def test_read_routes_and_checks_still_work(demo_client: TestClient) -> None:
    assert demo_client.get(f"{V1}/health").status_code == 200
    assert demo_client.get(f"{V1}/contracts").status_code == 200
    r = demo_client.post(f"{V1}/contracts/validate", json={"yaml": as_yaml(readings())})
    assert r.status_code == 200 and r.json()["valid"] is True


def test_unknown_methods_stay_405_outside_demo_mode(client: TestClient) -> None:
    assert client.delete(f"{V1}/contracts").status_code == 405


def test_demo_app_does_not_change_the_shared_routers(demo: Settings, settings: Settings) -> None:
    create_app(demo)
    with TestClient(create_app(settings)) as local:
        assert local.post(f"{V1}/contracts", content="x", headers=WRITE).status_code != 404
