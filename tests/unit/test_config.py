from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from pactline.config import Environment, Settings


def test_defaults_without_any_environment(clean_env: Path) -> None:
    s = Settings()
    assert s.env is Environment.LOCAL
    assert s.pg_port == 5432
    assert s.pg_password is None
    assert s.duckdb_memory_limit == "1.5GB"


def test_reads_prefixed_environment_variables(clean_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PACTLINE_ENV", "ci")
    monkeypatch.setenv("PACTLINE_PG_PORT", "6543")
    monkeypatch.setenv("PACTLINE_PG_PASSWORD", "s3cret-value")
    s = Settings()
    assert s.env is Environment.CI
    assert s.pg_port == 6543
    assert "port=6543" in s.postgres_conninfo()


def test_reads_dotenv_file(clean_env: Path) -> None:
    (clean_env / ".env").write_text("PACTLINE_PG_DB=from_dotenv\n")
    assert Settings().pg_db == "from_dotenv"


def test_password_is_never_shown_in_repr_or_dump(clean_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PACTLINE_PG_PASSWORD", "s3cret-value")
    s = Settings()
    assert "s3cret-value" not in repr(s)
    assert "s3cret-value" not in str(s.model_dump())
    assert "s3cret-value" not in s.model_dump_json()


def test_conninfo_requires_password(clean_env: Path) -> None:
    with pytest.raises(ValueError, match="PACTLINE_PG_PASSWORD"):
        Settings().postgres_conninfo()


@pytest.mark.parametrize(
    ("var", "value"),
    [
        ("PACTLINE_ENV", "production"),
        ("PACTLINE_PG_PORT", "70000"),
        ("PACTLINE_LOG_LEVEL", "LOUD"),
        ("PACTLINE_DUCKDB_MEMORY_LIMIT", "lots"),
    ],
)
def test_rejects_invalid_values(
    clean_env: Path, monkeypatch: pytest.MonkeyPatch, var: str, value: str
) -> None:
    monkeypatch.setenv(var, value)
    with pytest.raises(ValidationError):
        Settings()
