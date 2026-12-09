from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from pactline import __version__
from pactline.cli import EXIT_ERROR, EXIT_OK, EXIT_VIOLATIONS, app

runner = CliRunner()


def test_version_flag() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == EXIT_OK
    assert result.output.strip() == f"pactline {__version__}"


def test_version_command() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == EXIT_OK
    assert __version__ in result.output


def test_no_arguments_shows_help() -> None:
    result = runner.invoke(app, [])
    assert "doctor" in result.output


def test_unknown_command_is_a_usage_error() -> None:
    result = runner.invoke(app, ["no-such-command"])
    assert result.exit_code == EXIT_ERROR


def test_doctor_passes_in_repo_without_db(repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(repo_root)
    monkeypatch.setenv("PACTLINE_CONTRACTS_DIR", str(repo_root / "contracts"))
    result = runner.invoke(app, ["doctor", "--skip-db"])
    assert result.exit_code == EXIT_OK, result.output
    assert "3 passed, 0 failed" in result.output


def test_doctor_fails_when_contracts_missing(clean_env: Path) -> None:
    result = runner.invoke(app, ["doctor", "--skip-db"])
    assert result.exit_code == EXIT_VIOLATIONS
    assert "FAIL  contracts" in result.output


def test_doctor_reports_missing_password_without_crashing(clean_env: Path) -> None:
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == EXIT_VIOLATIONS
    assert "PACTLINE_PG_PASSWORD is not set" in result.output


def test_doctor_reports_unreachable_db_without_leaking_password(
    clean_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PACTLINE_PG_PASSWORD", "s3cret-value")
    monkeypatch.setenv("PACTLINE_PG_HOST", "127.0.0.1")
    monkeypatch.setenv("PACTLINE_PG_PORT", "1")  # nothing listens on port 1
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == EXIT_VIOLATIONS
    assert "FAIL  postgres" in result.output
    assert "s3cret-value" not in result.output


def test_doctor_invalid_settings_is_an_environment_error(
    clean_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PACTLINE_PG_PORT", "not-a-port")
    result = runner.invoke(app, ["doctor", "--skip-db"])
    assert result.exit_code == EXIT_ERROR


def test_package_layout_matches_architecture() -> None:
    import importlib

    for name in ["contracts", "engine", "sources", "pipelines", "monitoring", "store", "api", "ai"]:
        module = importlib.import_module(f"pactline.{name}")
        assert module.__doc__, f"pactline.{name} should say what it is for"
