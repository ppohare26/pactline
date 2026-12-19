"""Pipeline behaviour on the synthetic fleet: incremental loads, reruns, late data, retries,
permanent failures, duplicate deliveries, reconciliation and the gold layer.

Test ids from the master test plan: T-PIPE-001..005, 008, 009; DQ-01, 03, 08, 13, 17.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import shutil
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb
import pytest

from pactline.pipelines import gold
from pactline.pipelines.core import (
    DayResult,
    PartitionError,
    Pipeline,
    fingerprint,
    layer_fingerprints,
)
from pactline.pipelines.specs import REGISTRY, TELEMETRY, WEATHER, WORK_ORDERS
from pactline.sources.weather import WeatherError
from tests.pipeline_helpers import make_pipeline, store_rows, weather_transport

START = date(2026, 1, 1)


@dataclasses.dataclass
class Reference:
    pipe: Pipeline
    days: list[DayResult]
    prints: dict[str, str]


@pytest.fixture(scope="module")
def reference(tmp_path_factory: pytest.TempPathFactory, cmapss_dir: Path) -> Reference:
    """Three days loaded incrementally, then gold built: the result every rerun must reproduce."""
    pipe = make_pipeline(tmp_path_factory.mktemp("reference"), cmapss_dir)
    days = pipe.run_days(START, 3)
    assert gold.build(pipe.settings).success
    with pipe.connect() as con:
        prints = layer_fingerprints(con, ("silver", "quarantine", "gold"))
    return Reference(pipe, days, prints)


@pytest.fixture
def con_ref(reference: Reference) -> Iterator[duckdb.DuckDBPyConnection]:
    con = duckdb.connect(str(reference.pipe.settings.warehouse_path), read_only=True)
    yield con
    con.close()


def _telemetry(results: list[DayResult]):  # type: ignore[no-untyped-def]
    return [p for d in results for p in d.partitions if p.source == TELEMETRY.name]


# ---------------------------------------------------------------- T-PIPE-001 incremental loads
def test_each_partition_loads_once(reference: Reference, con_ref: duckdb.DuckDBPyConnection) -> None:
    batches = con_ref.execute(
        'SELECT "_batch_id", count(*) FROM silver.engine_telemetry GROUP BY 1 ORDER BY 1'
    ).fetchall()
    expected = [TELEMETRY.batch_id(h) for h in reference.pipe.keys(TELEMETRY, START, 3)]
    assert [b for b, _ in batches] == expected  # 72 hourly partitions, each once
    per_run = {p.batch_id: p.silver.counts.rows_valid for p in _telemetry(reference.days)}
    assert dict(batches) == per_run
    for table, n_batches in (("asset_registry", 3), ("work_orders", 3), ("weather_hourly", 3)):
        row = con_ref.execute(f'SELECT count(DISTINCT "_batch_id") FROM silver.{table}').fetchone()
        assert row == (n_batches,)


def test_watermark_advances_on_event_time(reference: Reference) -> None:
    marks = [p.silver.watermark for p in _telemetry(reference.days)]
    assert marks[0] is None  # nothing published before go-live
    seen = [m for m in marks[1:] if m is not None]
    assert len(seen) == len(marks) - 1
    assert seen == sorted(seen)  # never moves backwards
    assert seen[-1] > seen[0] + timedelta(days=2)
    # The watermark is event time, not arrival time: it trails the batch hour.
    last = _telemetry(reference.days)[-1]
    assert last.silver.watermark is not None and last.silver.watermark < datetime(2026, 1, 3, 23)


# ---------------------------------------------------------------- DQ-03 / FR-10
def test_every_run_reconciles(reference: Reference) -> None:
    for day in reference.days:
        for p in day.partitions:
            c = p.silver.counts
            assert c.reconciled, (p.batch_id, c)
            assert p.bronze.rows == c.rows_in  # bronze -> engine: nothing lost or invented


def test_clean_synthetic_fleet_raises_no_errors(reference: Reference) -> None:
    for day in reference.days:
        for p in day.partitions:
            assert p.silver.status == "succeeded"
            assert p.silver.counts.rows_quarantined == 0, p.batch_id
            assert not p.silver.failed_dataset_errors, (p.batch_id, p.silver.failed_dataset_errors)


def test_source_to_target_counts(reference: Reference, con_ref: duckdb.DuckDBPyConnection) -> None:
    sim = reference.pipe.simulation()
    delivered = sim.query("SELECT count(*) FROM feed WHERE batch_hour < $end", {"end": datetime(2026, 1, 4)})[
        0
    ][0]
    one = con_ref.execute
    redelivered = sum(
        p.silver.counts.rows_deduplicated for p in _telemetry(reference.days)
    )  # second copies of a re-sent batch
    assert one("SELECT count(*) FROM bronze.engine_telemetry").fetchone() == (delivered + redelivered,)
    assert one("SELECT count(*) FROM silver.engine_telemetry").fetchone() == (delivered,)
    assert one("SELECT count(*) FROM gold.fct_flight_cycle").fetchone() == (delivered,)


# ---------------------------------------------------------------- T-PIPE-002 / DQ-01 reruns
def test_rerunning_partitions_reproduces_silver_and_gold(reference: Reference, tmp_path: Path) -> None:
    pipe = make_pipeline(tmp_path, reference.pipe.settings.cmapss_dir)
    pipe.run_days(START, 3)
    # Rerun a whole day and, on top, one hour twice more: replaced, never duplicated.
    pipe.run_day(date(2026, 1, 2))
    hour = datetime(2026, 1, 2, 9)
    pipe.run_partition(TELEMETRY, hour)
    pipe.run_partition(TELEMETRY, hour)
    assert gold.build(pipe.settings).success
    with pipe.connect() as con:
        assert layer_fingerprints(con, ("silver", "quarantine", "gold")) == reference.prints
        bronze = con.execute(
            'SELECT count(*), count(DISTINCT "_row_hash" || "_source_file") FROM bronze.engine_telemetry'
        ).fetchone()
    assert bronze is not None and bronze[0] == bronze[1]  # bronze replaced per partition too


def test_landing_files_are_rewritten_byte_identically(reference: Reference) -> None:
    pipe = reference.pipe
    hour = datetime(2026, 1, 1, 12)
    rel = pipe.landed_files(TELEMETRY, hour)[0]
    before = pipe.landing.read_bytes(rel)
    pipe.land(TELEMETRY, hour)
    assert pipe.landing.read_bytes(rel) == before


# ---------------------------------------------------------------- T-PIPE-003 / DQ-17 late rows
def test_late_rows_within_the_window_merge_into_their_event_date(tmp_path: Path, cmapss_dir: Path) -> None:
    pipe = make_pipeline(tmp_path, cmapss_dir)
    pipe.sim_config = dataclasses.replace(pipe.sim_config, late_rate=0.2)  # many late rows
    results = pipe.run_days(START, 2)
    assert gold.build(pipe.settings).success
    late = [p for p in _telemetry(results) if p.silver.counts.rows_quarantined]
    assert late == []  # 1-5 h late is inside the 6 h lateness window: nothing quarantined
    with pipe.connect() as con:
        rows = con.execute(
            "SELECT count(*), count(*) FILTER (WHERE f.date_key <> CAST(strftime(f.gateway_received_at, "
            "'%Y%m%d') AS INTEGER)) FROM gold.fct_flight_cycle f WHERE f.arrival_delay_s >= 3600"
        ).fetchone()
    assert rows is not None and rows[0] > 50  # plenty of late rows arrived
    assert rows[1] > 0  # some crossed midnight and still count on their flight date
    with pipe.connect() as con:
        crossed = con.execute(
            "SELECT count(*) FROM gold.fct_flight_cycle WHERE date_key = 20260101 "
            "AND CAST(gateway_received_at AS DATE) = DATE '2026-01-02'"
        ).fetchone()
    assert crossed is not None and crossed[0] > 0


# ---------------------------------------------------------------- DQ-08 duplicate delivery
def test_duplicate_gateway_batch_is_deduplicated_and_counted(tmp_path: Path, cmapss_dir: Path) -> None:
    pipe = make_pipeline(tmp_path, cmapss_dir)
    pipe.sim_config = dataclasses.replace(pipe.sim_config, duplicate_batch_rate=1.0)
    pipe.run_partition(REGISTRY, START)
    res = pipe.run_partition(TELEMETRY, datetime(2026, 1, 1, 8))
    assert len(res.landed) == 2  # the batch arrived twice
    c = res.silver.counts
    assert c.rows_in == 2 * c.rows_valid and c.rows_deduplicated == c.rows_valid > 0
    assert c.reconciled


# ---------------------------------------------------------------- T-PIPE-004 / DQ-13 retries
def test_transient_weather_errors_are_retried_then_load(tmp_path: Path, cmapss_dir: Path) -> None:
    calls: list[str] = []
    pipe = make_pipeline(tmp_path, cmapss_dir, transport=weather_transport(fail_first=2, calls=calls))
    res = pipe.run_partition(WEATHER, START)
    assert len(calls) == 3  # two 503s, then success
    assert res.silver.counts.rows_valid == 72


# ---------------------------------------------------------------- T-PIPE-005 permanent failure
def test_permanent_source_failure_fails_with_no_partial_writes(tmp_path: Path, cmapss_dir: Path) -> None:
    calls: list[str] = []
    pipe = make_pipeline(tmp_path, cmapss_dir, transport=weather_transport(always=503, calls=calls))
    with pytest.raises(WeatherError, match="gave up after 3 retries"):
        pipe.run_partition(WEATHER, START)
    assert len(calls) == 4  # 1 try + 3 retries (FR-12)
    assert pipe.landed_files(WEATHER, START) == []
    with pipe.connect() as con:
        tables = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    assert "weather_hourly" not in tables  # nothing written anywhere


def test_client_errors_are_not_retried(tmp_path: Path, cmapss_dir: Path) -> None:
    calls: list[str] = []
    pipe = make_pipeline(tmp_path, cmapss_dir, transport=weather_transport(always=400, calls=calls))
    with pytest.raises(WeatherError, match="HTTP 400"):
        pipe.run_partition(WEATHER, START)
    assert len(calls) == 1


def test_landed_weather_is_not_fetched_again(reference: Reference) -> None:
    rel = reference.pipe.landed_files(WEATHER, START)[0]
    before = reference.pipe.landing.read_bytes(rel)
    reference.pipe.weather.transport = weather_transport(always=500)  # would fail if called
    try:
        assert reference.pipe.land(WEATHER, START) == [rel]
    finally:
        reference.pipe.weather.transport = weather_transport()
    assert reference.pipe.landing.read_bytes(rel) == before


# ---------------------------------------------------------------- partitions and order
def test_partitions_outside_the_calendar_are_refused(reference: Reference) -> None:
    with pytest.raises(PartitionError, match="outside the simulated calendar"):
        reference.pipe.land(REGISTRY, date(2025, 12, 31))
    with pytest.raises(PartitionError):
        reference.pipe.keys(TELEMETRY, date(2026, 1, 3), 2)


def test_bronze_needs_landed_files(tmp_path: Path, cmapss_dir: Path) -> None:
    pipe = make_pipeline(tmp_path, cmapss_dir)
    with pipe.connect() as con, pytest.raises(PartitionError, match="land it first"):
        pipe.bronze(con, REGISTRY, START)


def test_telemetry_needs_the_registry_first(tmp_path: Path, cmapss_dir: Path) -> None:
    from pactline.engine.rules import CompileError

    pipe = make_pipeline(tmp_path, cmapss_dir)
    with pytest.raises(CompileError, match="load asset_registry before"):
        pipe.run_partition(TELEMETRY, datetime(2026, 1, 1, 3))


def test_work_order_changes_are_one_row_each(con_ref: duckdb.DuckDBPyConnection) -> None:
    row = con_ref.execute(
        "SELECT count(*), count(DISTINCT (work_order_id, updated_at)), count(DISTINCT work_order_id) "
        "FROM silver.work_orders"
    ).fetchone()
    assert row is not None and row[0] == row[1] and row[2] < row[0]  # several changes per order
    gold_orders = con_ref.execute("SELECT count(*) FROM gold.fct_work_order").fetchone()
    assert gold_orders == (row[2],)


# ---------------------------------------------------------------- T-PIPE-008 dbt build
def test_gold_builds_every_model_and_passes_every_dbt_test(reference: Reference) -> None:
    result = gold.build(reference.pipe.settings)
    assert result.success and result.failures == {}
    models = {k.split(".")[-1] for k in result.statuses if k.startswith("model.")}
    assert models == {
        "dim_asset",
        "dim_base",
        "dim_date",
        "fct_flight_cycle",
        "fct_work_order",
        "agg_asset_health_daily",
        "ml_rul_features",
    }
    tests = [k for k in result.statuses if k.startswith("test.")]
    assert len(tests) >= 30
    grain = [t for t in tests if "unique" in t]
    assert len(grain) >= 7  # a uniqueness (grain) test on every table that has a key


def test_gold_contracts_pass_and_slopes_need_two_cycles(reference: Reference) -> None:
    """Gold consumer contracts (Stage 5) and D-018: a one-cycle window has no slope (NULL, not NaN)."""
    results = gold.check_contracts(reference.pipe.settings)
    assert {r.object_name for r in results} == {"fct_flight_cycle", "ml_rul_features"}
    assert all(gold.gold_passed(r) and r.counts.rows_in > 0 for r in results)
    with reference.pipe.connect() as con:
        first = con.execute(
            "SELECT count(*), count(t24_slope_20), count(*) FILTER (WHERE isnan(t24_slope_20)) "
            "FROM gold.ml_rul_features WHERE window_cycles = 1"
        ).fetchone()
    recorded = store_rows(
        reference.pipe.settings,
        "SELECT count(DISTINCT object_name) FROM pipeline_run WHERE kind = 'gold_check'",
    )
    assert first is not None and first[0] > 0 and first[1:] == (0, 0)
    assert recorded == [(2,)]


def test_gold_contracts_catch_nan_and_duplicate_rows(reference: Reference, tmp_path: Path) -> None:
    """The gold check only reads gold: violations are reported, never repaired or moved."""
    copy = tmp_path / "w.duckdb"
    shutil.copy(reference.pipe.settings.warehouse_path, copy)
    settings = reference.pipe.settings.model_copy(update={"warehouse_path": copy})
    with duckdb.connect(str(copy)) as con:
        con.execute(
            "UPDATE gold.ml_rul_features SET t24_slope_20 = 'NaN'::DOUBLE "
            "WHERE rowid = (SELECT min(rowid) FROM gold.ml_rul_features)"
        )
        con.execute("INSERT INTO gold.fct_flight_cycle SELECT * FROM gold.fct_flight_cycle LIMIT 1")
        before = layer_fingerprints(con, ("gold",))
    res = {r.object_name: r for r in gold.check_contracts(settings)}
    rul, ffc = res["ml_rul_features"], res["fct_flight_cycle"]
    assert not gold.gold_passed(rul) and rul.counts.rows_quarantined == 1
    assert any(r.failed_rows == 1 and "t24_slope_20" in r.key for r in rul.rule_results)
    assert not gold.gold_passed(ffc) and ffc.counts.rows_deduplicated == 1
    with duckdb.connect(str(copy)) as con:
        assert layer_fingerprints(con, ("gold",)) == before


def test_gold_rebuild_is_byte_identical(reference: Reference) -> None:
    gold.build(reference.pipe.settings)
    with reference.pipe.connect() as con:
        again = layer_fingerprints(con, ("gold",))
    assert again == {k: v for k, v in reference.prints.items() if k.startswith("gold.")}


def test_data_quality_coverage_counts_quarantined_cycles(tmp_path: Path, cmapss_dir: Path) -> None:
    pipe = make_pipeline(tmp_path, cmapss_dir)
    pipe.run_partition(REGISTRY, START)
    pipe.run_partition(WEATHER, START)
    pipe.run_partition(WORK_ORDERS, START)
    pipe.run_partition(TELEMETRY, datetime(2026, 1, 1, 6))
    with pipe.connect() as con:
        serial, cycle = con.execute(
            "SELECT engine_serial, cycle FROM silver.engine_telemetry ORDER BY 1, 2 LIMIT 1"
        ).fetchone() or ("", 0)
        # Move one valid row to quarantine as if it had failed a rule.
        con.execute(
            "INSERT INTO quarantine.engine_telemetry BY NAME SELECT * EXCLUDE (_warned_rules), "
            "['x'] AS _failed_rules, CAST([] AS VARCHAR[]) AS _warned_rules, now() AS _quarantined_at, 'open' AS _replay_status "
            "FROM silver.engine_telemetry WHERE engine_serial = $s AND cycle = $c",
            {"s": serial, "c": cycle},
        )
        con.execute(
            "DELETE FROM silver.engine_telemetry WHERE engine_serial = $s AND cycle = $c",
            {"s": serial, "c": cycle},
        )
    assert gold.build(pipe.settings).success
    with pipe.connect() as con:
        row = con.execute(
            "SELECT cycles_valid, cycles_quarantined, dq_coverage FROM gold.agg_asset_health_daily "
            "WHERE engine_serial = $s",
            {"s": serial},
        ).fetchall()
    total_q = sum(r[1] for r in row)
    assert total_q == 1
    assert any(r[2] < 1 for r in row)


# ---------------------------------------------------------------- T-PIPE-009 SCD2
def test_base_transfer_creates_a_new_dim_asset_version(tmp_path: Path, cmapss_dir: Path) -> None:
    pipe = make_pipeline(tmp_path, cmapss_dir)
    pipe.sim_config = dataclasses.replace(pipe.sim_config, transfer_rate=1.0)
    for d in range(3):
        day = START + timedelta(days=d)
        pipe.run_partition(REGISTRY, day)
        pipe.run_partition(WORK_ORDERS, day)
        pipe.run_partition(WEATHER, day)
    assert gold.build(pipe.settings).success
    sim = pipe.simulation()
    moved = sim.query(
        "SELECT engine_serial, transfer_day, base_code, transfer_base FROM engines "
        "WHERE transfer_day IN (1, 2) ORDER BY engine_serial LIMIT 1"
    )
    assert moved, "the seeded plan has transfers on day 2 or 3"
    serial, tday, old_base, new_base = moved[0]
    with pipe.connect() as con:
        versions = con.execute(
            "SELECT base_code, valid_from, valid_to, is_current FROM gold.dim_asset "
            "WHERE engine_serial = $s ORDER BY valid_from",
            {"s": serial},
        ).fetchall()
    moved_on = START + timedelta(days=int(tday))
    bases = [v[0] for v in versions]
    assert old_base in bases and new_base in bases
    new = next(v for v in versions if v[0] == new_base and v[1] == moved_on)
    before = versions[versions.index(new) - 1]
    assert before[2] == moved_on - timedelta(days=1)  # previous version closes the day before
    assert versions[-1][3] is True and all(v[3] is False for v in versions[:-1])


# ---------------------------------------------------------------- ADR-0005 swappable landing
def test_landing_can_be_any_fsspec_filesystem(tmp_path: Path, cmapss_dir: Path) -> None:
    pipe = make_pipeline(tmp_path, cmapss_dir, landing_url="memory://pactline-test-landing")
    try:
        pipe.run_partition(REGISTRY, START)
        res = pipe.run_partition(TELEMETRY, datetime(2026, 1, 1, 2))
        assert res.silver.counts.rows_valid > 0
        assert not (tmp_path / "landing").exists()
    finally:
        pipe.landing.fs.rm(pipe.landing.root, recursive=True)


# ---------------------------------------------------------------- T-NFR-006 logs
def test_pipeline_logs_are_json_with_run_id(
    tmp_path: Path, cmapss_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from pactline.logs import JsonFormatter

    pipe = make_pipeline(tmp_path, cmapss_dir)
    with caplog.at_level(logging.INFO, logger="pactline"):
        pipe.run_partition(REGISTRY, START, run_id="run-abc")
        pipe.run_partition(TELEMETRY, datetime(2026, 1, 1, 1), run_id="run-def")
    records = [r for r in caplog.records if r.name.startswith("pactline")]
    assert len(records) >= 4
    fmt = JsonFormatter()
    for rec in records:
        doc = json.loads(fmt.format(rec))
        assert doc["run_id"] in {"run-abc", "run-def"}
        assert doc["partition"] and doc["msg"]
    silver = [json.loads(fmt.format(r)) for r in records if r.getMessage() == "silver loaded"]
    assert {d["rows_in"] >= 0 for d in silver} == {True}


def test_fingerprint_ignores_row_order_and_run_columns(tmp_path: Path) -> None:
    con = duckdb.connect(str(tmp_path / "f.duckdb"))
    con.execute("CREATE SCHEMA s")
    con.execute("CREATE TABLE s.a (x INTEGER, _run_id VARCHAR)")
    con.execute("INSERT INTO s.a VALUES (1, 'r1'), (2, 'r1')")
    one = fingerprint(con, "s", "a", ("_run_id",))
    con.execute("DELETE FROM s.a")
    con.execute("INSERT INTO s.a VALUES (2, 'r2'), (1, 'r2')")
    assert fingerprint(con, "s", "a", ("_run_id",)) == one
    assert fingerprint(con, "s", "missing") == "absent"
    con.close()
