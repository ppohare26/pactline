"""Needs PostgreSQL from `make up` (locally) or the CI service container."""

from __future__ import annotations

import psycopg
import pytest
from typer.testing import CliRunner

from pactline.cli import EXIT_OK, app
from pactline.config import Settings

pytestmark = pytest.mark.integration


@pytest.fixture
def settings() -> Settings:
    s = Settings()
    if s.pg_password is None:
        pytest.fail("PACTLINE_PG_PASSWORD is not set; run `make env` and `make up` first")
    return s


def test_postgres_is_version_16(settings: Settings) -> None:
    with psycopg.connect(settings.postgres_conninfo(), connect_timeout=5) as conn:
        row = conn.execute("SHOW server_version_num").fetchone()
    assert row is not None
    assert 160000 <= int(row[0]) < 170000


def test_can_create_and_roll_back_a_table(settings: Settings) -> None:
    with (
        psycopg.connect(settings.postgres_conninfo(), connect_timeout=5) as conn,
        conn.transaction(force_rollback=True),
    ):
        conn.execute("CREATE TEMP TABLE smoke (id int PRIMARY KEY)")
        conn.execute("INSERT INTO smoke VALUES (1)")
        row = conn.execute("SELECT count(*) FROM smoke").fetchone()
        assert row == (1,)


def test_doctor_passes_against_running_database(settings: Settings) -> None:
    result = CliRunner().invoke(app, ["doctor"])
    assert result.exit_code == EXIT_OK, result.output
    assert "PASS  postgres" in result.output
