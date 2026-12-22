from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
# Never reach a real local model from a test: port 9 (discard) refuses at once, so the summary
# path falls back to the template; tests of the model path inject a fake chat. Set for the whole
# session, not per test, so settings built by module- or session-scoped fixtures see it too (D-039).
NO_MODEL_URL = "http://127.0.0.1:9"


def pytest_configure(config: pytest.Config) -> None:
    os.environ["PACTLINE_OLLAMA_URL"] = NO_MODEL_URL


@pytest.fixture(scope="session")
def _metadata_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """An empty, migrated SQLite metadata store, migrated once and copied for each test."""
    from sqlalchemy import make_url

    from pactline.store import db

    path = tmp_path_factory.mktemp("metadata") / "template.sqlite"
    db.upgrade(make_url(f"sqlite:///{path}"))
    db.dispose_all()
    return path


@pytest.fixture(autouse=True)
def metadata_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, _metadata_template: Path
) -> Iterator[str]:
    """Every test gets its own metadata store (SQLite, ADR-0003), set in PACTLINE_METADATA_URL."""
    from pactline.config import get_settings
    from pactline.store import db

    path = tmp_path / "metadata.sqlite"
    shutil.copyfile(_metadata_template, path)
    url = f"sqlite:///{path}"
    monkeypatch.setenv("PACTLINE_METADATA_URL", url)
    monkeypatch.setenv("PACTLINE_OLLAMA_URL", NO_MODEL_URL)  # in case a test changed it
    get_settings.cache_clear()
    yield url
    get_settings.cache_clear()
    db.dispose_all()


@pytest.fixture
def repo_root() -> Path:
    return ROOT


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Run with no PACTLINE_* variables and no .env file, from an empty directory."""
    import os

    for key in list(os.environ):
        if key.startswith("PACTLINE_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture(scope="session")
def cmapss_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Synthetic C-MAPSS-shaped files shared by pipeline tests (generated, never committed)."""
    from tests.pipeline_helpers import write_synthetic_cmapss

    return write_synthetic_cmapss(tmp_path_factory.mktemp("cmapss"))
