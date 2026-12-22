"""The RUL experiment, reduced, on the real NASA C-MAPSS files (FR-25, T-EXP-001).

Eight simulated days and one model seed: checks the three arms build, the unenforced arm
really holds the quarantined rows, and every arm is scored on the same clean test engines.
The full 60-day, 5-seed run is `make experiment` (docs/qa/rul-experiment.md).
Marked `data`: needs `make data`. Runs in the CI `real-data` job.
"""

from __future__ import annotations

import os
from pathlib import Path

import duckdb
import pytest

from pactline.ai import rul
from pactline.config import Settings

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(os.environ.get("PACTLINE_CMAPSS_DIR", ROOT / "data" / "landing" / "cmapss"))

pytestmark = [
    pytest.mark.data,
    pytest.mark.skipif(not (DATA / "train_FD001.txt").exists(), reason=f"C-MAPSS files not found in {DATA}"),
]


def _count(settings: Settings, sql: str) -> int:
    con = duckdb.connect(str(settings.warehouse_path), read_only=True)
    try:
        row = con.execute(sql).fetchone()
        return int(row[0]) if row else 0
    finally:
        con.close()


def test_a_reduced_experiment_builds_three_arms_and_scores_them(tmp_path: Path) -> None:
    pytest.importorskip("sklearn")
    config = rul.ExperimentConfig(days=8, model_seeds=(0,), spikes=6, stuck=1)
    base = Settings(cmapss_dir=DATA, contracts_dir=ROOT / "contracts")
    result = rul.run(base, tmp_path, config)

    arms = {a: rul.arm_settings(base, tmp_path, a, config) for a in rul.ARMS}
    quarantined = _count(arms["with_pactline"], "SELECT count(*) FROM quarantine.engine_telemetry")
    assert quarantined > 0
    assert result["quarantined_rows_released"] == quarantined
    silver = {a: _count(s, "SELECT count(*) FROM silver.engine_telemetry") for a, s in arms.items()}
    assert silver["without_pactline"] == silver["with_pactline"] + quarantined
    assert _count(arms["clean"], "SELECT count(*) FROM quarantine.engine_telemetry") == 0

    assert result["gold_with_pactline_success"] and result["gold_without_pactline_models_success"]
    assert all(result["labelled_rows"][a] > 0 for a in rul.ARMS)
    assert result["split"]["0"]["test_rows"] > 0
    for arm in rul.ARMS:
        assert len(result["scores"][arm]["per_seed_rmse"]) == 1
        assert 0 < result["scores"][arm]["rmse"]["mean"] <= config.rul_cap
    assert "| without pactline |" in rul.report_markdown(result)
