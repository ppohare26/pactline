"""RUL experiment helpers and CLI (FR-25, T-EXP-001). The full run is in tests/data/test_rul_real.py."""

from __future__ import annotations

import json
import random
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from pactline.ai import rul
from pactline.cli import app

runner = CliRunner()


def test_the_fault_schedule_is_reproducible_and_leaves_day_one_clean() -> None:
    config = rul.ExperimentConfig(days=10, spikes=6, stuck=2, unit_switch_share=0.05)
    specs = config.fault_specs()
    assert specs == rul.ExperimentConfig(days=10, spikes=6, stuck=2, unit_switch_share=0.05).fault_specs()
    assert specs != rul.ExperimentConfig(days=10, spikes=6, stuck=2, sim_seed=8).fault_specs()
    kinds = [s.split("@")[0] for s in specs]
    assert kinds.count("dq06-unit-switch") == round(0.05 * 9 * 24)
    assert kinds.count("dq18-t50-spike") == 6
    assert kinds.count("dq07-stuck-sensor") == 2
    assert all(s.split("@")[1] >= "2026-01-02T00" for s in specs)
    assert len({s.split("@")[1] for s in specs if not s.startswith("dq07")}) == len(specs) - 2


def test_a_one_day_experiment_has_no_fault_windows() -> None:
    assert rul.ExperimentConfig(days=1).fault_specs() == []


def test_the_engine_split_is_stable_per_seed_and_close_to_the_share() -> None:
    engines = [f"ESN-{i:05d}" for i in range(2000)]
    split = [rul.is_test(e, 0, 0.3) for e in engines]
    assert split == [rul.is_test(e, 0, 0.3) for e in engines]
    assert 0.27 < sum(split) / len(split) < 0.33
    assert split != [rul.is_test(e, 1, 0.3) for e in engines]


def _rows(n_engines: int, noise: float, seed: int) -> list[dict[str, Any]]:
    rng = random.Random(seed)  # noqa: S311 - test data
    rows = []
    for e in range(n_engines):
        life = rng.randint(120, 250)
        for cycle in range(1, life + 1):
            rul_cycles = life - cycle
            wear = cycle / life
            row: dict[str, Any] = {"engine_serial": f"ESN-{e:05d}", "cycle": cycle, "rul_cycles": rul_cycles}
            for name in rul.FEATURES:
                row[name] = wear + rng.gauss(0, noise)
            rows.append(row)
    return rows


def test_scoring_tests_every_arm_on_the_clean_test_engines_and_ranks_noise_worse() -> None:
    clean = _rows(30, 0.02, 1)
    noisy = [dict(r, **{f: r[f] + random.Random(i).gauss(0, 1.0) for f in rul.FEATURES})  # noqa: S311
             for i, r in enumerate(clean)]  # fmt: skip
    config = rul.ExperimentConfig(model_seeds=(0, 1))
    scores, split = rul.score_arms(
        {"clean": clean, "with_pactline": clean, "without_pactline": noisy}, config
    )
    assert set(split) == {"0", "1"}
    assert all(s["test_rows"] > 0 for s in split.values())
    assert scores["clean"].rmse == scores["with_pactline"].rmse  # same data, same seed: same model
    for arm in rul.ARMS:
        assert len(scores[arm].rmse) == 2
    assert min(scores["without_pactline"].rmse) > max(scores["clean"].rmse)
    assert scores["clean"].as_dict()["rmse"]["mean"] < 40  # the cap is 125; the model learned something


def _result() -> dict[str, Any]:
    arm = {"rmse": {"mean": 20.1, "std": 0.5}, "mae": {"mean": 15.0, "std": 0.4}}
    return {
        "config": {"days": 60, "sim_seed": 7, "model_seeds": [0, 1], "rul_cap": 125, "test_share": 0.3,
                   "fault_windows": {"dq06-unit-switch": 3}},
        "quarantined_rows_released": 42,
        "labelled_rows": dict.fromkeys(rul.ARMS, 100),
        "scores": dict.fromkeys(rul.ARMS, arm),
        "rmse_difference_without_minus_with": {"mean": 1.5, "per_seed": [1.0, 2.0]},
        "duration_s": 3.0,
    }  # fmt: skip


def test_the_report_has_one_row_per_arm_and_the_difference() -> None:
    text = rul.report_markdown(_result())
    for label in ("| clean |", "| with pactline |", "| without pactline |"):
        assert label in text
    assert "released in the no-enforcement arm: 42" in text
    assert "RMSE without minus with Pactline: 1.5 (per seed: 1.0, 2.0)" in text


def _settings_env(monkeypatch: pytest.MonkeyPatch, cmapss: Path) -> None:
    monkeypatch.setenv("PACTLINE_CMAPSS_DIR", str(cmapss))
    from pactline.config import get_settings

    get_settings.cache_clear()


def test_cli_runs_the_experiment_and_writes_both_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "cm").mkdir()
    (tmp_path / "cm" / "train_FD001.txt").write_text("1 1\n")
    _settings_env(monkeypatch, tmp_path / "cm")
    seen: dict[str, Any] = {}

    def fake_run(
        settings: Any, work: Path, config: rul.ExperimentConfig, progress: Any = None
    ) -> dict[str, Any]:
        seen.update(work=work, config=config)
        return _result()

    monkeypatch.setattr(rul, "run", fake_run)
    work = tmp_path / "arms"
    (work / "clean").mkdir(parents=True)  # a previous run's arm is replaced
    out, out_json = tmp_path / "r" / "report.md", tmp_path / "r" / "result.json"
    res = runner.invoke(app, ["experiment", "rul", "--days", "9", "--seeds", "2", "--work", str(work),
                              "--out", str(out), "--out-json", str(out_json)])  # fmt: skip
    assert res.exit_code == 0, res.output
    assert seen["config"].days == 9 and seen["config"].model_seeds == (0, 1)
    assert seen["config"].start == date(2026, 1, 1)
    assert not (work / "clean").exists()
    assert "| clean |" in out.read_text()
    assert json.loads(out_json.read_text())["quarantined_rows_released"] == 42


def test_cli_refuses_to_clear_a_folder_it_did_not_make(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "cm").mkdir()
    (tmp_path / "cm" / "train_FD001.txt").write_text("1 1\n")
    _settings_env(monkeypatch, tmp_path / "cm")
    monkeypatch.setattr(rul, "run", lambda *a, **k: pytest.fail("must not run"))
    (tmp_path / "keep.txt").write_text("mine")
    res = runner.invoke(app, ["experiment", "rul", "--work", str(tmp_path)])
    assert res.exit_code == 2
    assert "not experiment arms" in res.output
    assert (tmp_path / "keep.txt").read_text() == "mine"


def test_cli_needs_the_cmapss_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _settings_env(monkeypatch, tmp_path / "missing")
    res = runner.invoke(app, ["experiment", "rul", "--work", str(tmp_path / "w")])
    assert res.exit_code == 2
    assert "make data" in res.output


def test_cli_needs_scikit_learn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.util

    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda n, *a: None if n == "sklearn" else real(n, *a))
    res = runner.invoke(app, ["experiment", "rul", "--work", str(tmp_path / "w")])
    assert res.exit_code == 2
    assert "scikit-learn" in res.output


def test_cli_reports_an_experiment_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "cm").mkdir()
    (tmp_path / "cm" / "train_FD001.txt").write_text("1 1\n")
    _settings_env(monkeypatch, tmp_path / "cm")

    def boom(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise rul.ExperimentError("no labelled rows")

    monkeypatch.setattr(rul, "run", boom)
    res = runner.invoke(app, ["experiment", "rul", "--work", str(tmp_path / "w")])
    assert res.exit_code == 2
    assert "no labelled rows" in res.output
