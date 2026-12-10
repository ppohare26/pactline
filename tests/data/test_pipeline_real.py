"""The pipelines on the real NASA C-MAPSS files and the live Open-Meteo API.

Marked `data`: needs `make data` (and network for the weather API). Runs in the CI `real-data` job.
"""

from __future__ import annotations

import os
from datetime import date, datetime
from pathlib import Path

import pytest

from pactline.pipelines import gold
from pactline.pipelines.specs import WEATHER
from pactline.sources.weather import BASES, OpenMeteoClient, rows
from tests.pipeline_helpers import make_pipeline

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(os.environ.get("PACTLINE_CMAPSS_DIR", ROOT / "data" / "landing" / "cmapss"))

pytestmark = [
    pytest.mark.data,
    pytest.mark.skipif(not (DATA / "train_FD001.txt").exists(), reason=f"C-MAPSS files not found in {DATA}"),
]


def test_one_real_day_loads_clean_and_builds_gold(tmp_path: Path) -> None:
    pipe = make_pipeline(tmp_path, DATA.resolve(), days=60)
    results = pipe.run_days(date(2026, 1, 1), 1)
    tel = [p for p in results[0].partitions if p.source == "engine_telemetry"]
    assert len(tel) == 24
    assert sum(p.silver.counts.rows_valid for p in tel) > 1000
    for p in results[0].partitions:
        assert p.silver.counts.reconciled
        assert p.silver.counts.rows_quarantined == 0, p.batch_id
        assert not p.silver.failed_dataset_errors, (p.batch_id, p.silver.failed_dataset_errors)
    built = gold.build(pipe.settings)
    assert built.success, built.failures


def test_hourly_volume_matches_the_calibrated_contract(tmp_path: Path) -> None:
    """tel_batch_volume [20, 250] was calibrated on the full 60-day simulation (seed 7)."""
    sim = make_pipeline(tmp_path, DATA.resolve(), days=60).simulation()
    lo, hi, n = sim.query(
        "SELECT min(c), max(c), count(*) FROM (SELECT batch_hour, count(*) AS c FROM feed GROUP BY 1)"
    )[0]
    assert n == 60 * 24  # every hour delivers something
    assert lo >= 20 and hi * 2 <= 250  # even a batch delivered twice fits
    assert hi * 0.2 < 20  # an 80% drop from the busiest hour is still caught (DQ-10)


def test_live_open_meteo_day() -> None:
    """The real archive API, one day, three bases (no key; free non-commercial use)."""
    doc = OpenMeteoClient(timeout_s=30, backoff_s=2).fetch_day(date(2026, 1, 15))
    got = rows(doc)
    assert len(got) == 24 * len(BASES)
    assert {r[0] for r in got} == {b.code for b in BASES}
    assert all(r[2] is not None and -50 <= r[2] <= 55 for r in got)
    assert got[0][1] == datetime(2026, 1, 15, 0, 0)
    desert = [r[2] for r in got if r[0] == "BASE-DSRT"]
    northern = [r[2] for r in got if r[0] == "BASE-NRTH"]
    assert sum(desert) / 24 > sum(northern) / 24  # January: Phoenix is warmer than Fairbanks


def test_weather_partition_from_the_live_api(tmp_path: Path) -> None:
    pipe = make_pipeline(tmp_path, DATA.resolve(), days=60)
    pipe.weather = OpenMeteoClient(timeout_s=30, backoff_s=2)
    res = pipe.run_partition(WEATHER, date(2026, 1, 15))
    assert res.silver.counts.rows_valid == 72 and not res.silver.failed_dataset_errors
