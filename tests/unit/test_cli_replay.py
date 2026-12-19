"""`pactline quarantine`, `pactline replay` (T-CLI-004, FR-09) and the Stage 5 pipeline options:
`pipeline run --fault`, `pipeline faults`, `pipeline gold`. This is the `make demo` story."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
import yaml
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
        "PACTLINE_WEATHER_URL": "https://127.0.0.1:9/unreachable",
    }
    for k, v in values.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()
    pipe = make_pipeline(tmp_path, cmapss_dir)
    pipe.land(WEATHER, date(2026, 1, 1))
    yield tmp_path
    get_settings.cache_clear()


def _fixed_contract(target: Path) -> Path:
    """The work-orders contract, now allowing the new type (a non-breaking minor change)."""
    doc = yaml.safe_load((ROOT / "contracts" / "work_orders.odcs.yaml").read_text())
    prop = next(p for p in doc["schema"][0]["properties"] if p["name"] == "work_order_type")
    prop["enum"].append({"value": "oil_analysis"})
    doc["version"] = "2.1.0"
    out = target / "work_orders.odcs.yaml"
    out.write_text(yaml.safe_dump(doc, sort_keys=False))
    return out


def test_t_cli_004_quarantine_fix_replay(env: Path) -> None:
    res = runner.invoke(
        app, ["pipeline", "run", "--no-gold", "--json", "--fault", "cmms-new-type@2026-01-01"]
    )
    assert res.exit_code == 1, res.output  # rows quarantined
    summary = json.loads(res.stdout)
    assert summary["sources"]["work_orders"]["rows_quarantined"] > 0
    assert summary["incident_candidates"] >= 1 and len(summary["incident_fingerprints"]) >= 1

    res = runner.invoke(app, ["quarantine", "--json"])
    assert res.exit_code == 0
    [batch] = json.loads(res.stdout)
    assert batch["table"] == "work_orders" and batch["batch_id"] == "WOX-20260101"
    assert batch["rules"] == {"work_orders.work_order_type:enum": batch["open_rows"]}
    text = runner.invoke(app, ["quarantine", "work_orders"]).stdout
    assert "WOX-20260101" in text and "work_order_type:enum" in text

    # The current contract still rejects the rows: replay changes nothing and says why.
    res = runner.invoke(app, ["replay", "work_orders"])
    assert res.exit_code == 1 and "still failing  work_orders.work_order_type:enum" in res.stdout

    fixed = _fixed_contract(env)
    assert (
        runner.invoke(app, ["diff", str(ROOT / "contracts" / "work_orders.odcs.yaml"), str(fixed)]).exit_code
        == 0
    )
    res = runner.invoke(app, ["replay", "work_orders", "--contract", str(fixed), "--gold", "--json"])
    assert res.exit_code == 0, res.output
    out = json.loads(res.stdout)
    [b] = out["batches"]
    assert (
        b["contract_version"] == "2.1.0"
        and b["rows_quarantined"] == 0
        and b["rows_valid"] == batch["open_rows"]
    )
    assert out["gold"]["success"] is True

    res = runner.invoke(app, ["replay", "work_orders", "--contract", str(fixed)])
    assert res.exit_code == 0 and "nothing to replay" in res.stdout
    assert runner.invoke(app, ["quarantine"]).stdout.strip() == "no open quarantined rows"
    res = runner.invoke(app, ["quarantine", "--all", "--json"])
    assert [(b["batch_id"], b["open_rows"]) for b in json.loads(res.stdout)] == [("WOX-20260101", 0)]


def test_replay_errors_exit_2(env: Path, tmp_path: Path) -> None:
    assert runner.invoke(app, ["pipeline", "run", "--no-gold"]).exit_code == 0
    assert runner.invoke(app, ["replay", "no_such_table"]).exit_code == 2
    bad = tmp_path / "bad.odcs.yaml"
    bad.write_text("apiVersion: v3.2.0\nkind: DataContract\n")
    res = runner.invoke(app, ["replay", "work_orders", "--contract", str(bad)])
    assert res.exit_code == 2 and "invalid contract" in res.output


def test_pipeline_faults_lists_every_scenario(env: Path) -> None:
    res = runner.invoke(app, ["pipeline", "faults"])
    assert res.exit_code == 0
    for sid in ("dq04-new-column", "dq09-outage", "dq19-type-change", "cmms-new-type"):
        assert sid in res.stdout


def test_an_unknown_fault_is_a_usage_error(env: Path) -> None:
    res = runner.invoke(app, ["pipeline", "run", "--fault", "dq99-nope"])
    assert res.exit_code == 2 and "unknown fault" in res.output


def test_a_blocked_batch_and_sla_breaches_exit_1(env: Path) -> None:
    res = runner.invoke(
        app, ["pipeline", "run", "--no-gold", "--json", "--fault", "dq05-missing-column@2026-01-01T03",
              "--fault", "dq09-outage@2026-01-01T12"],
    )  # fmt: skip
    assert res.exit_code == 1
    s = json.loads(res.stdout)
    assert s["blocked_batches"] == ["GW-20260101T03"]
    assert s["missing_batches"] == [f"GW-20260101T{h}" for h in range(12, 18)]
    assert any("tel_freshness" in b for b in s["sla_breaches"])
    text = runner.invoke(
        app, ["pipeline", "run", "--no-gold", "--fault", "dq05-missing-column@2026-01-01T03"]
    )
    assert "blocked: GW-20260101T03" in text.stdout and "incident candidates" in text.stdout


def test_pipeline_gold_builds_and_checks_gold_contracts(env: Path) -> None:
    assert runner.invoke(app, ["pipeline", "run", "--no-gold"]).exit_code == 0
    res = runner.invoke(app, ["pipeline", "gold", "--json"])
    assert res.exit_code == 0, res.output
    g = json.loads(res.stdout)
    assert g["success"] and set(g["contracts"]) == {"fct_flight_cycle", "ml_rul_features"}
    text = runner.invoke(app, ["pipeline", "gold"]).stdout
    assert "gold contract fct_flight_cycle: PASS" in text
