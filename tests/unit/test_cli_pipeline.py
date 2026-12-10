"""`pactline pipeline run|fingerprint` (FR-21 exit codes; same code path as Dagster)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pactline.cli import app
from pactline.config import get_settings
from pactline.pipelines.specs import WEATHER
from tests.pipeline_helpers import ROOT, make_pipeline

runner = CliRunner()


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cmapss_dir: Path) -> Iterator[Path]:
    values = {
        "PACTLINE_WAREHOUSE_PATH": str(tmp_path / "warehouse" / "pactline.duckdb"),
        "PACTLINE_LANDING_URL": str(tmp_path / "landing"),
        "PACTLINE_CMAPSS_DIR": str(cmapss_dir),
        "PACTLINE_CONTRACTS_DIR": str(ROOT / "contracts"),
        "PACTLINE_DBT_PROJECT_DIR": str(ROOT / "transform"),
        "PACTLINE_SIM_DAYS": "3",
        # Any call to the real weather API would fail: weather is pre-landed below.
        "PACTLINE_WEATHER_URL": "https://127.0.0.1:9/unreachable",
    }
    for k, v in values.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()
    pipe = make_pipeline(tmp_path, cmapss_dir)  # same paths; fake API
    for d in range(2):
        pipe.land(WEATHER, date(2026, 1, 1 + d))
    yield tmp_path
    get_settings.cache_clear()


def test_run_loads_days_and_builds_gold(env: Path) -> None:
    res = runner.invoke(app, ["pipeline", "run", "--days", "1", "--json"])
    assert res.exit_code == 0, res.output
    summary = json.loads(res.stdout)
    assert summary["start"] == "2026-01-01" and summary["blocked_batches"] == []
    tel = summary["sources"]["engine_telemetry"]
    assert tel["batches"] == 24 and tel["rows_in"] == tel["rows_valid"] + tel["rows_deduplicated"]
    assert summary["gold"]["success"] is True


def test_text_summary_and_no_gold(env: Path) -> None:
    res = runner.invoke(app, ["pipeline", "run", "--start", "2026-01-02", "--no-gold"])
    assert res.exit_code == 0, res.output
    assert "engine_telemetry" in res.stdout and "batches=24" in res.stdout and "gold:" not in res.stdout


def test_logs_go_to_stderr_as_json(env: Path) -> None:
    res = runner.invoke(app, ["pipeline", "run", "--no-gold", "--json"])
    assert res.exit_code == 0
    lines = [json.loads(line) for line in res.stderr.splitlines() if line.startswith("{")]
    assert lines and all("run_id" in d for d in lines)
    assert {d["run_id"] for d in lines} == {json.loads(res.stdout)["run_id"]}


def test_outside_the_calendar_is_a_usage_error(env: Path) -> None:
    res = runner.invoke(app, ["pipeline", "run", "--start", "2027-01-01"])
    assert res.exit_code == 2
    assert "outside the simulated calendar" in res.stderr


def test_fingerprint_prints_every_table(env: Path) -> None:
    assert runner.invoke(app, ["pipeline", "run", "--days", "1"]).exit_code == 0
    res = runner.invoke(app, ["pipeline", "fingerprint", "--layers", "silver,gold"])
    assert res.exit_code == 0
    lines = res.stdout.splitlines()
    assert any(line.startswith("silver.engine_telemetry") for line in lines)
    assert any(line.startswith("gold.fct_flight_cycle") for line in lines)


def test_a_failing_dbt_test_exits_1(env: Path) -> None:
    assert runner.invoke(app, ["pipeline", "run", "--days", "1", "--no-gold"]).exit_code == 0
    import duckdb

    con = duckdb.connect(str(env / "warehouse" / "pactline.duckdb"))
    # Duplicate one silver row: the gold grain test on (engine_serial, cycle) must fail.
    con.execute("INSERT INTO silver.engine_telemetry SELECT * FROM silver.engine_telemetry LIMIT 1")
    con.close()
    res = runner.invoke(app, ["pipeline", "run", "--days", "1"])
    assert res.exit_code == 0  # the rerun replaces the partition, so the duplicate is gone again
    con = duckdb.connect(str(env / "warehouse" / "pactline.duckdb"))
    con.execute("INSERT INTO silver.engine_telemetry SELECT * FROM silver.engine_telemetry LIMIT 1")
    con.close()
    res = runner.invoke(app, ["pipeline", "run", "--start", "2026-01-02", "--days", "1"])
    assert res.exit_code == 1
    assert "FAIL" in res.stdout and "unique_combination_of_columns_fct_flight_cycle" in res.stdout
