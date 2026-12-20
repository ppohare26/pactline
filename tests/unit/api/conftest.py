from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from pactline.api.app import create_app
from pactline.config import Settings
from tests.engine_helpers import contract_doc, prop

KEY = "test-key-0123456789abcdef"  # test-only value, not a secret  # gitleaks:allow
WRITE = {"X-API-Key": KEY}


def readings(version: str = "1.0.0", maximum: float = 10) -> dict[str, Any]:
    return contract_doc(
        [
            prop("k", "INTEGER", required=True, primaryKey=True, primaryKeyPosition=1),
            prop("v", logicalTypeOptions={"minimum": 0, "maximum": maximum}),
        ],
        name="readings",
        version=version,
    )


def as_yaml(doc: dict[str, Any]) -> str:
    return yaml.safe_dump(doc, sort_keys=False)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(api_key=KEY, warehouse_path=tmp_path / "wh.duckdb")  # type: ignore[arg-type]


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings), raise_server_exceptions=False) as c:
        yield c
