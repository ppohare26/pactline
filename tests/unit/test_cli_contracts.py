"""`pactline validate`, `check`, `diff`: T-CLI-001 … T-CLI-003 (FR-21)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import duckdb
import pytest
import yaml
from typer.testing import CliRunner

from pactline.cli import EXIT_ERROR, EXIT_OK, EXIT_VIOLATIONS, app
from pactline.config import Settings
from tests.engine_helpers import contract_doc, prop
from tests.pipeline_helpers import store_rows

runner = CliRunner()
ROOT = Path(__file__).resolve().parents[2]


def test_validate_shipped_contracts() -> None:  # T-CLI-001
    r = runner.invoke(app, ["validate", str(ROOT / "contracts")])
    assert r.exit_code == EXIT_OK, r.output
    assert "4 passed, 0 failed" in r.output


def test_validate_invalid_and_missing(tmp_path: Path) -> None:  # T-CLI-001
    bad = tmp_path / "bad.odcs.yaml"
    bad.write_text(yaml.safe_dump(contract_doc([prop("Bad")])))
    assert runner.invoke(app, ["validate", str(bad)]).exit_code == EXIT_VIOLATIONS
    assert runner.invoke(app, ["validate", str(tmp_path / "nope")]).exit_code == EXIT_ERROR
    empty = tmp_path / "empty"
    empty.mkdir()
    assert runner.invoke(app, ["validate", str(empty)]).exit_code == EXIT_ERROR
    (tmp_path / "broken.odcs.yaml").write_text("a: [unclosed\n")
    assert runner.invoke(app, ["validate", str(tmp_path / "broken.odcs.yaml")]).exit_code == EXIT_ERROR


def test_validate_defaults_to_settings_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PACTLINE_CONTRACTS_DIR", str(ROOT / "contracts"))
    r = runner.invoke(app, ["validate"])
    assert r.exit_code == EXIT_OK
    assert "6 passed, 0 failed" in r.output and "ml_rul_features.odcs.yaml" in r.output  # gold included


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    doc = contract_doc(
        [
            prop("k", "INTEGER", required=True, primaryKey=True, primaryKeyPosition=1),
            prop("v", logicalTypeOptions={"minimum": 0, "maximum": 10}),
        ],
        name="readings",
    )
    (tmp_path / "readings.odcs.yaml").write_text(yaml.safe_dump(doc))
    return tmp_path


def _parquet(path: Path, rows: str) -> Path:
    with duckdb.connect() as con:
        con.execute(f"COPY (SELECT * FROM (VALUES {rows}) t(k, v)) TO '{path}' (FORMAT parquet)")
    return path


def test_check_routes_and_exits_1_when_quarantined(workdir: Path) -> None:  # T-CLI-002
    data = _parquet(workdir / "b.parquet", "(1, 1.0), (2, 99.0)")
    wh = workdir / "wh.duckdb"
    r = runner.invoke(
        app,
        ["check", str(workdir / "readings.odcs.yaml"), str(data), "--warehouse", str(wh), "--batch-id", "B1"],
    )
    assert r.exit_code == EXIT_VIOLATIONS, r.output
    assert "valid=1 quarantined=1" in r.output and "reconciliation: OK" in r.output
    with duckdb.connect(str(wh)) as con:
        assert con.execute("SELECT count(*) FROM silver.readings").fetchone() == (1,)
        assert con.execute("SELECT _batch_id FROM quarantine.readings").fetchone() == ("B1",)
    assert store_rows(Settings(), "SELECT kind, rows_quarantined FROM pipeline_run") == [("check", 1)]


def test_replay_a_checked_batch_after_widening_the_range(workdir: Path) -> None:  # T-CLI-004
    """A table loaded with `pactline check` (no pipeline) replays with every other batch as context."""
    data = _parquet(workdir / "b.parquet", "(1, 1.0), (2, 99.0)")
    wh = workdir / "wh.duckdb"
    contract = workdir / "readings.odcs.yaml"
    args = ["check", str(contract), str(data), "--warehouse", str(wh), "--batch-id", "B1"]
    assert runner.invoke(app, args).exit_code == EXIT_VIOLATIONS
    wide = yaml.safe_load(contract.read_text())
    wide["schema"][0]["properties"][1]["logicalTypeOptions"]["maximum"] = 100
    wide["version"] = "1.1.0"
    fixed = workdir / "fixed" / "readings.odcs.yaml"
    fixed.parent.mkdir()
    fixed.write_text(yaml.safe_dump(wide))
    r = runner.invoke(app, ["replay", "readings", "--contract", str(fixed), "--warehouse", str(wh)])
    assert r.exit_code == EXIT_OK, r.output
    assert "B1: contract v1.1.0  in=1 replayed=1 still_quarantined=0" in r.output
    with duckdb.connect(str(wh)) as con:
        assert con.execute("SELECT count(*) FROM silver.readings").fetchone() == (2,)
    assert store_rows(Settings(), "SELECT kind FROM pipeline_run ORDER BY id") == [("check",), ("replay",)]


def test_check_clean_batch_exits_0_and_json(workdir: Path) -> None:  # T-CLI-002
    data = workdir / "b.csv"
    data.write_text("k,v\n1,1.0\n2,2.0\n")
    r = runner.invoke(
        app,
        [
            "check",
            str(workdir / "readings.odcs.yaml"),
            str(data),
            "--warehouse",
            str(workdir / "w.duckdb"),
            "--json",
        ],
    )
    assert r.exit_code == EXIT_OK, r.output
    payload = json.loads(r.output)
    assert payload["counts"]["rows_valid"] == 2 and payload["status"] == "succeeded"


def test_check_errors_exit_2(workdir: Path) -> None:
    contract = str(workdir / "readings.odcs.yaml")
    wh = ["--warehouse", str(workdir / "w.duckdb")]
    assert runner.invoke(app, ["check", contract, str(workdir / "x.xlsx"), *wh]).exit_code == EXIT_ERROR
    assert runner.invoke(app, ["check", contract, str(workdir / "missing.csv"), *wh]).exit_code == EXIT_ERROR
    assert (
        runner.invoke(app, ["check", str(workdir / "none.odcs.yaml"), str(workdir / "x.csv"), *wh]).exit_code
        == EXIT_ERROR
    )
    bad = workdir / "bad.odcs.yaml"
    bad.write_text(yaml.safe_dump(contract_doc([prop("Bad")])))
    r = runner.invoke(app, ["check", str(bad), str(workdir / "x.csv"), *wh])
    assert r.exit_code == EXIT_ERROR and "invalid contract" in r.output


def test_check_blocked_batch(workdir: Path) -> None:
    data = workdir / "b.csv"
    data.write_text("v\n1.0\n")
    r = runner.invoke(
        app,
        ["check", str(workdir / "readings.odcs.yaml"), str(data), "--warehouse", str(workdir / "w.duckdb")],
    )
    assert r.exit_code == EXIT_VIOLATIONS and "BLOCKED" in r.output


def test_check_real_contract_needs_fk_target(tmp_path: Path) -> None:
    shutil.copytree(ROOT / "contracts", tmp_path / "c")
    data = tmp_path / "t.csv"
    data.write_text("engine_serial\nESN-FD001-001\n")
    r = runner.invoke(
        app,
        [
            "check",
            str(tmp_path / "c/engine_telemetry.odcs.yaml"),
            str(data),
            "--warehouse",
            str(tmp_path / "w.duckdb"),
        ],
    )
    assert r.exit_code == EXIT_VIOLATIONS and "BLOCKED" in r.output  # missing required columns block first


def _versions(tmp_path: Path, mutate: bool) -> tuple[str, str]:
    old = contract_doc([prop("a"), prop("b")])
    new = contract_doc(
        [prop("a")] if mutate else [prop("a"), prop("b"), prop("c", "VARCHAR")], version="1.1.0"
    )
    (tmp_path / "old.odcs.yaml").write_text(yaml.safe_dump(old))
    (tmp_path / "new.odcs.yaml").write_text(yaml.safe_dump(new))
    return str(tmp_path / "old.odcs.yaml"), str(tmp_path / "new.odcs.yaml")


def test_diff_breaking_exits_1(tmp_path: Path) -> None:  # T-CLI-003
    r = runner.invoke(app, ["diff", *_versions(tmp_path, True)])
    assert r.exit_code == EXIT_VIOLATIONS
    assert "BC-01" in r.output and "verdict: BREAKING" in r.output and "major version" in r.output


def test_diff_non_breaking_exits_0_and_json(tmp_path: Path) -> None:  # T-CLI-003
    r = runner.invoke(app, ["diff", *_versions(tmp_path, False), "--json"])
    assert r.exit_code == EXIT_OK
    payload = json.loads(r.output)
    assert payload["verdict"] == "non-breaking" and payload["changes"][0]["bc"] == "BC-10"


def test_diff_invalid_contract_exits_2(tmp_path: Path) -> None:
    old, _ = _versions(tmp_path, False)
    assert runner.invoke(app, ["diff", old, str(tmp_path / "missing.odcs.yaml")]).exit_code == EXIT_ERROR


def test_diff_of_a_copy_outside_the_contracts_dir_resolves_relationships(tmp_path: Path) -> None:
    """D-010: the CI gate diffs against a version checked out into a temporary directory."""
    old = tmp_path / "old" / "work_orders.odcs.yaml"
    old.parent.mkdir()
    text = (ROOT / "contracts" / "work_orders.odcs.yaml").read_text()
    old.write_text(text.replace("version: 2.0.0", "version: 1.9.0", 1))
    res = runner.invoke(app, ["diff", str(old), str(ROOT / "contracts" / "work_orders.odcs.yaml")])
    assert res.exit_code == 0, res.output  # loaded and compared; only the version differs
    assert "NO CHANGES" in res.stdout
    alone = runner.invoke(
        app,
        [
            "diff",
            str(old),
            str(ROOT / "contracts" / "work_orders.odcs.yaml"),
            "--contracts-dir",
            str(tmp_path),
        ],
    )
    assert alone.exit_code == 2 and "relationship target" in alone.stderr  # no registry contract anywhere
