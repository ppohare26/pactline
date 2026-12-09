"""The shipped telemetry contract on the real NASA C-MAPSS files (T-ENG-026 and seeded faults).

Needs the dataset: `make data` downloads it (checksum-verified) into data/landing/cmapss, or set
PACTLINE_CMAPSS_DIR. Without it these tests are skipped, and the QA report says so; raw data is
never committed (data-sources.md).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import duckdb
import pytest

from pactline.contracts.loader import load_contracts
from pactline.contracts.models import Contract
from pactline.engine.runner import Engine, RunResult
from pactline.sources import cmapss

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(os.environ.get("PACTLINE_CMAPSS_DIR", ROOT / "data" / "landing" / "cmapss"))

pytestmark = [
    pytest.mark.data,
    pytest.mark.skipif(not (DATA / "train_FD001.txt").exists(), reason=f"C-MAPSS files not found in {DATA}"),
]


@pytest.fixture(scope="module")
def contract() -> Contract:
    return load_contracts(ROOT / "contracts")["engine_telemetry"]


@pytest.fixture
def con() -> Iterator[duckdb.DuckDBPyConnection]:
    c = duckdb.connect()
    yield c
    c.close()


def _failures(r: RunResult) -> dict[str, int]:
    return {x.key: x.failed_rows for x in r.rule_results if x.failed_rows}


@pytest.mark.parametrize("split", ["train", "test"])
def test_clean_data_has_no_row_failures(
    con: duckdb.DuckDBPyConnection, contract: Contract, split: str
) -> None:
    """T-ENG-026: every real row passes, including constant-by-design channels and all 6 regimes."""
    n = cmapss.load_telemetry(con, DATA, split=split)
    cmapss.load_registry(con, "cmapss_telemetry")
    r = Engine(con).run(contract, "cmapss_telemetry")
    assert r.status == "succeeded"
    assert _failures(r) == {}
    assert r.counts.rows_valid == n and r.counts.reconciled


def _faulty(con: duckdb.DuckDBPyConnection, sql: str) -> RunResult:
    cmapss.load_telemetry(con, DATA, subsets=("FD001", "FD002"))
    cmapss.load_registry(con, "cmapss_telemetry")
    con.execute(sql)
    return Engine(con).run(load_contracts(ROOT / "contracts")["engine_telemetry"], "cmapss_telemetry")


def test_stuck_sensor_detected_only_on_that_channel(con: duckdb.DuckDBPyConnection) -> None:  # DQ-07
    r = _faulty(
        con,
        "UPDATE cmapss_telemetry SET nc_core_speed_rpm = 9050.0 WHERE engine_serial = 'ESN-FD001-007' AND cycle BETWEEN 50 AND 89",
    )
    assert _failures(r) == {"tel_stuck_sensor[nc_core_speed_rpm]": 40}


SPIKE = "UPDATE cmapss_telemetry SET t50_lpt_outlet_temp_r = t50_lpt_outlet_temp_r + {d} WHERE engine_serial = 'ESN-FD002-010' AND cycle = 120"


def test_spike_detected_without_flagging_the_next_cycle(con: duckdb.DuckDBPyConnection) -> None:  # DQ-18
    # +150 degR is ~40x the median cycle-to-cycle change of T50 (3.9 degR, docs/qa/profiling-cmapss.md)
    assert _failures(_faulty(con, SPIKE.format(d=150))) == {"tel_t50_spike": 1}


def test_spike_below_detection_floor_is_not_flagged(con: duckdb.DuckDBPyConnection) -> None:
    # +60 degR (~15x) is inside what clean data already shows (up to 16.3x), so it must pass
    assert _failures(_faulty(con, SPIKE.format(d=60))) == {}


def test_unit_switch_to_celsius_detected(con: duckdb.DuckDBPyConnection) -> None:  # DQ-06
    r = _faulty(
        con,
        "UPDATE cmapss_telemetry SET t2_fan_inlet_temp_r = (t2_fan_inlet_temp_r - 491.67) * 5 / 9 WHERE engine_serial = 'ESN-FD002-003'",
    )
    rows = con.execute(
        "SELECT count(*) FROM cmapss_telemetry WHERE engine_serial = 'ESN-FD002-003'"
    ).fetchone()
    assert rows is not None
    assert _failures(r) == {"tel_t2_regime_range": rows[0]}


def test_counter_reset_detected(con: duckdb.DuckDBPyConnection) -> None:  # DQ-16
    r = _faulty(
        con,
        "UPDATE cmapss_telemetry SET cycle = cycle - 100 WHERE engine_serial = 'ESN-FD001-020' AND cycle = 150",
    )
    assert _failures(r)["tel_cycle_monotonic"] == 1


def test_unknown_engine_detected(con: duckdb.DuckDBPyConnection) -> None:  # DQ-11
    r = _faulty(con, "DELETE FROM silver.asset_registry WHERE engine_serial = 'ESN-FD001-001'")
    rows = con.execute(
        "SELECT count(*) FROM cmapss_telemetry WHERE engine_serial = 'ESN-FD001-001'"
    ).fetchone()
    assert rows is not None
    assert _failures(r) == {"engine_telemetry.engine_serial:fk": rows[0]}
