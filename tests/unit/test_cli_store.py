"""`pactline db`, `contracts publish`, `incidents`, `lineage` and `serve` (Stage 6)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from pactline.cli import EXIT_ERROR, EXIT_OK, EXIT_VIOLATIONS, app
from pactline.config import Settings
from pactline.contracts.models import Severity
from pactline.engine.runner import RuleResult, RunCounts, RunResult
from pactline.store.db import head_revision
from pactline.store.runs import record_run
from tests.engine_helpers import contract_doc, prop

runner = CliRunner()
ROOT = Path(__file__).resolve().parents[2]


def test_db_upgrade_and_current(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PACTLINE_METADATA_URL", f"sqlite:///{tmp_path / 'fresh.sqlite'}")
    assert runner.invoke(app, ["db", "current"]).exit_code == EXIT_VIOLATIONS  # not migrated yet
    r = runner.invoke(app, ["db", "upgrade"])
    assert r.exit_code == EXIT_OK and f"at revision {head_revision()}" in r.output
    assert runner.invoke(app, ["db", "upgrade"]).exit_code == EXIT_OK  # idempotent
    assert runner.invoke(app, ["db", "current"]).exit_code == EXIT_OK


def test_db_upgrade_without_a_store_is_an_error(clean_env: Path) -> None:
    r = runner.invoke(app, ["db", "upgrade"])
    assert r.exit_code == EXIT_ERROR and "PACTLINE_PG_PASSWORD" in r.output


def test_db_upgrade_never_prints_the_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PACTLINE_METADATA_URL", "postgresql+psycopg://u:s3cret@127.0.0.1:1/x")
    r = runner.invoke(app, ["db", "upgrade"])
    assert r.exit_code == EXIT_ERROR and "s3cret" not in r.output and "***" in r.output


def test_publish_the_contracts_folder_twice_then_a_conflict(tmp_path: Path) -> None:
    r = runner.invoke(
        app, ["contracts", "publish", str(ROOT / "contracts"), str(ROOT / "contracts" / "gold")]
    )
    assert r.exit_code == EXIT_OK, r.output
    assert r.output.count("published") == 6
    again = runner.invoke(app, ["contracts", "publish", str(ROOT / "contracts")])
    assert again.exit_code == EXIT_OK and again.output.count("unchanged") == 4
    # One file alone: its relationship to asset_registry resolves against the registry.
    alone = runner.invoke(app, ["contracts", "publish", str(ROOT / "contracts" / "work_orders.odcs.yaml")])
    assert alone.exit_code == EXIT_OK and "unchanged pactline-work-orders" in alone.output
    doc = contract_doc([prop("k", "INTEGER")], name="x")
    path = tmp_path / "x.odcs.yaml"
    path.write_text(yaml.safe_dump(doc))
    assert runner.invoke(app, ["contracts", "publish", str(path)]).exit_code == EXIT_OK
    doc["schema"][0]["properties"].append(prop("extra"))
    path.write_text(yaml.safe_dump(doc))
    r = runner.invoke(app, ["contracts", "publish", str(path)])
    assert r.exit_code == EXIT_VIOLATIONS and "refused" in r.output  # T-CON-008
    path.write_text(yaml.safe_dump(contract_doc([prop("Bad")], name="x")))
    assert runner.invoke(app, ["contracts", "publish", str(path)]).exit_code == EXIT_VIOLATIONS
    path.write_text("a: [unclosed\n")  # unreadable: reported, nothing published
    r = runner.invoke(app, ["contracts", "publish", str(path)])
    assert r.exit_code == EXIT_VIOLATIONS and f"invalid   {path}" in r.output


def _incident() -> int:
    res = RunResult("r", "c", "1", "t", "B", "succeeded", RunCounts(3, 2, 1, 0, 0),
                    rule_results=[RuleResult("t.v:range", "v", "range", Severity.ERROR, 1)])  # fmt: skip
    return record_run(Settings(), res, "load").opened[0]


def test_incidents_list_ack_resolve() -> None:
    assert "no incidents" in runner.invoke(app, ["incidents", "list"]).output
    iid = _incident()
    r = runner.invoke(app, ["incidents", "list"])
    assert f"#{iid}" in r.output and "open" in r.output
    assert runner.invoke(app, ["incidents", "ack", str(iid)]).exit_code == EXIT_OK
    r = runner.invoke(app, ["incidents", "resolve", str(iid), "--root-cause", "sensor swap"])
    assert r.exit_code == EXIT_OK and "resolved" in r.output
    assert runner.invoke(app, ["incidents", "ack", str(iid)]).exit_code == EXIT_VIOLATIONS
    assert runner.invoke(app, ["incidents", "resolve", "999"]).exit_code == EXIT_ERROR
    assert runner.invoke(app, ["incidents", "list"]).output.strip() == "no incidents"
    [row] = json.loads(runner.invoke(app, ["incidents", "list", "--all", "--json"]).output)
    assert row["status"] == "resolved" and row["root_cause"] == "sensor swap"


def test_lineage_refresh_and_show() -> None:
    assert runner.invoke(app, ["lineage", "show", "silver/work_orders"]).exit_code == EXIT_VIOLATIONS
    r = runner.invoke(app, ["lineage", "refresh"])
    assert r.exit_code == EXIT_OK and "edges" in r.output
    r = runner.invoke(app, ["lineage", "show", "silver/work_orders"])
    assert (
        r.exit_code == EXIT_OK and "silver/asset_registry" in r.output and "gold/fct_work_order" in r.output
    )


def test_serve_runs_uvicorn_on_the_configured_address(monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn

    seen: dict[str, object] = {}
    monkeypatch.setattr(uvicorn, "run", lambda app_, **kw: seen.update(kw, app=app_))
    assert runner.invoke(app, ["serve"]).exit_code == EXIT_OK
    assert (seen["host"], seen["port"]) == ("127.0.0.1", 8000)


def test_check_without_a_store_fails_before_touching_the_warehouse(clean_env: Path) -> None:
    doc = contract_doc([prop("k", "INTEGER")], name="x")
    (clean_env / "x.odcs.yaml").write_text(yaml.safe_dump(doc))
    (clean_env / "b.csv").write_text("k\n1\n")
    wh = clean_env / "wh.duckdb"
    r = runner.invoke(
        app, ["check", str(clean_env / "x.odcs.yaml"), str(clean_env / "b.csv"), "--warehouse", str(wh)]
    )
    assert r.exit_code == EXIT_ERROR and "metadata store" in r.output
    assert not wh.exists()


def test_doctor_checks_the_metadata_store_and_the_api(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PACTLINE_CONTRACTS_DIR", str(ROOT / "contracts"))
    r = runner.invoke(app, ["doctor", "--api-url", "http://127.0.0.1:1"])
    assert "PASS  metadata" in r.output and "sqlite" in r.output
    assert "FAIL  api" in r.output and r.exit_code == EXIT_VIOLATIONS


def test_an_empty_setting_counts_as_unset(clean_env: Path) -> None:
    (clean_env / ".env").write_text("PACTLINE_PG_APP_PASSWORD=\nPACTLINE_API_KEY=\n")
    s = Settings()
    assert s.pg_app_password is None and s.api_key is None
