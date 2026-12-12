from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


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
