"""Dagster definitions: asset graph and lineage, partitions, pools and retries, and
T-PIPE-007 / DQ-02 (a 3-day backfill gives exactly the result of 72 hourly runs)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import dagster as dg
import pytest

from pactline.pipelines import definitions
from pactline.pipelines.core import Pipeline, layer_fingerprints
from pactline.pipelines.definitions import WAREHOUSE_POOL, build_definitions
from tests.pipeline_helpers import make_pipeline, store_rows

RANGE_START = "dagster/asset_partition_range_start"
RANGE_END = "dagster/asset_partition_range_end"
START_DAY = date(2026, 1, 1)
SOURCES = ("asset_registry", "work_orders", "weather_hourly", "engine_telemetry")


def _defs(pipe: Pipeline) -> dg.Definitions:
    return build_definitions(pipe.settings, pipe)


def _graph(defs: dg.Definitions) -> dg.AssetGraph:  # type: ignore[name-defined]
    return defs.resolve_asset_graph()


def test_every_layer_is_an_asset(tmp_path: Path, cmapss_dir: Path) -> None:
    graph = _graph(_defs(make_pipeline(tmp_path, cmapss_dir)))
    keys = {"/".join(k.path) for k in graph.get_all_asset_keys()}
    for src in SOURCES:
        for layer in ("landing", "bronze", "silver", "quarantine"):
            assert f"{layer}/{src}" in keys
    gold_models = {
        "dim_asset",
        "dim_base",
        "dim_date",
        "fct_flight_cycle",
        "fct_work_order",
        "agg_asset_health_daily",
        "ml_rul_features",
    }
    assert {f"gold/{m}" for m in gold_models} <= keys


def test_lineage_runs_from_landing_to_gold(tmp_path: Path, cmapss_dir: Path) -> None:
    graph = _graph(_defs(make_pipeline(tmp_path, cmapss_dir)))

    def up(key: str) -> set[str]:
        node = graph.get(dg.AssetKey(key.split("/")))
        return {"/".join(k.path) for k in node.parent_keys}

    assert up("bronze/engine_telemetry") == {"landing/engine_telemetry"}
    assert up("silver/engine_telemetry") == {"bronze/engine_telemetry", "silver/asset_registry"}
    assert "silver/engine_telemetry" in up("gold/fct_flight_cycle")
    assert "quarantine/engine_telemetry" in up("gold/agg_asset_health_daily")
    assert "silver/work_orders" in up("gold/fct_work_order")


def test_partitions_pools_and_retries(tmp_path: Path, cmapss_dir: Path) -> None:
    defs = _defs(make_pipeline(tmp_path, cmapss_dir))
    graph = _graph(defs)
    tel = graph.get(dg.AssetKey(["silver", "engine_telemetry"]))
    reg = graph.get(dg.AssetKey(["silver", "asset_registry"]))
    assert isinstance(tel.partitions_def, dg.HourlyPartitionsDefinition)
    assert isinstance(reg.partitions_def, dg.DailyPartitionsDefinition)
    assert len(tel.partitions_def.get_partition_keys()) == 72  # 3 simulated days
    for key in (["bronze", "engine_telemetry"], ["silver", "engine_telemetry"], ["gold", "fct_flight_cycle"]):
        node = graph.get(dg.AssetKey(key))
        assert node.pools == {WAREHOUSE_POOL}
    assert (
        graph.get(dg.AssetKey(["silver", "engine_telemetry"])).backfill_policy
        == dg.BackfillPolicy.single_run()
    )
    assert definitions.STEP_RETRY.max_retries == 2
    assert defs.executor is not None and defs.executor.name == "in_process"


def test_lazy_entry_point_builds_definitions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cmapss_dir: Path
) -> None:
    from pactline.config import get_settings

    monkeypatch.setenv("PACTLINE_WAREHOUSE_PATH", str(tmp_path / "w.duckdb"))
    monkeypatch.setenv("PACTLINE_CMAPSS_DIR", str(cmapss_dir))
    get_settings.cache_clear()
    try:
        defs = definitions.defs()
        assert defs.resolve_job_def("hourly_telemetry") is not None
        assert {s.name for s in defs.schedules or []} == {
            "daily_sources_schedule",
            "hourly_telemetry_schedule",
        }
    finally:
        get_settings.cache_clear()


def test_schedules_are_stopped_by_default(tmp_path: Path, cmapss_dir: Path) -> None:
    # Owner's rule: nothing runs on its own. A schedule fires only if someone turns it on in
    # the Dagster UI while `make dagster` runs.
    repo = _defs(make_pipeline(tmp_path, cmapss_dir)).get_repository_def()
    assert repo.schedule_defs
    assert all(s.default_status is dg.DefaultScheduleStatus.STOPPED for s in repo.schedule_defs)
    assert not repo.sensor_defs


def test_backfill_equals_incremental_hourly_runs(tmp_path: Path, cmapss_dir: Path) -> None:
    """T-PIPE-007 / DQ-02: 3 days as one backfill vs 3 daily + 72 hourly runs, then gold."""
    incremental = make_pipeline(tmp_path / "incremental", cmapss_dir)
    defs = _defs(incremental)
    instance = dg.DagsterInstance.ephemeral()
    daily, hourly = defs.resolve_job_def("daily_sources"), defs.resolve_job_def("hourly_telemetry")
    runs = 0
    for day in ("2026-01-01", "2026-01-02", "2026-01-03"):
        assert daily.execute_in_process(partition_key=day, instance=instance).success
        runs += 1
        for h in range(24):
            assert hourly.execute_in_process(partition_key=f"{day}-{h:02d}:00", instance=instance).success
            runs += 1
    assert runs == 75
    assert defs.resolve_job_def("gold_build").execute_in_process(instance=instance).success

    backfill = make_pipeline(tmp_path / "backfill", cmapss_dir)
    bdefs = _defs(backfill)
    binstance = dg.DagsterInstance.ephemeral()
    assert (
        bdefs.resolve_job_def("daily_sources")
        .execute_in_process(instance=binstance, tags={RANGE_START: "2026-01-01", RANGE_END: "2026-01-03"})
        .success
    )
    assert (
        bdefs.resolve_job_def("hourly_telemetry")
        .execute_in_process(
            instance=binstance, tags={RANGE_START: "2026-01-01-00:00", RANGE_END: "2026-01-03-23:00"}
        )
        .success
    )
    assert bdefs.resolve_job_def("gold_build").execute_in_process(instance=binstance).success

    with incremental.connect() as con:
        a = layer_fingerprints(con, ("silver", "quarantine", "gold"))
    with backfill.connect() as con:
        b = layer_fingerprints(con, ("silver", "quarantine", "gold"))
    assert len(a) >= 15
    assert a == b
    assert int(a["silver.engine_telemetry"].split(":")[0]) > 5000


# ---------------------------------------------------------------- Stage 5: asset checks
def test_contract_checks_are_asset_checks(tmp_path: Path, cmapss_dir: Path) -> None:
    graph = _graph(_defs(make_pipeline(tmp_path, cmapss_dir)))
    checks = {(("/".join(k.asset_key.path)), k.name) for k in graph.asset_check_keys}
    for src in SOURCES:
        for name in definitions.SILVER_CHECKS:
            assert (f"silver/{src}", name) in checks
    assert {("gold/fct_flight_cycle", "contract"), ("gold/ml_rul_features", "contract")} <= checks


def _evaluations(result: dg.ExecuteInProcessResult) -> dict[tuple[str, str], dg.AssetCheckEvaluation]:
    return {("/".join(e.asset_key.path), e.check_name): e for e in result.get_asset_check_evaluations()}


def test_faults_surface_as_failed_checks_without_failing_the_run(tmp_path: Path, cmapss_dir: Path) -> None:
    """DQ-05, DQ-19 and DQ-09 through Dagster: the steps succeed (the pipeline handled the
    problem); the checks fail; ops records the same outcomes as the CLI path."""
    from pactline.sources import faults

    chosen = [
        "dq05-missing-column@2026-01-01T03",
        "dq19-type-change@2026-01-01T04",
        "dq09-outage@2026-01-01T06",
    ]
    pipe = make_pipeline(tmp_path, cmapss_dir, faults=[faults.parse(f, START_DAY) for f in chosen])
    defs = _defs(pipe)
    instance = dg.DagsterInstance.ephemeral()
    assert (
        defs.resolve_job_def("daily_sources")
        .execute_in_process(partition_key="2026-01-01", instance=instance)
        .success
    )
    hourly = defs.resolve_job_def("hourly_telemetry")
    res = hourly.execute_in_process(
        instance=instance, tags={RANGE_START: "2026-01-01-00:00", RANGE_END: "2026-01-01-12:00"}
    )
    assert res.success
    ev = _evaluations(res)
    schema = ev[("silver/engine_telemetry", "contract_schema")]
    assert not schema.passed and schema.severity == dg.AssetCheckSeverity.ERROR
    assert "GW-20260101T03" in str(schema.metadata["batches"].value)
    assert "GW-20260101T04" in str(schema.metadata["batches"].value)
    assert not ev[("silver/engine_telemetry", "volume")].passed  # outage hours
    assert not ev[("silver/engine_telemetry", "freshness")].passed
    assert ev[("silver/engine_telemetry", "reconciliation")].passed
    rows = store_rows(
        pipe.settings, "SELECT partition_key, status FROM pipeline_run WHERE status <> 'succeeded' ORDER BY 1"
    )
    assert rows[:2] == [("GW-20260101T03", "blocked"), ("GW-20260101T04", "blocked")]
    assert [s for _, s in rows[2:]] == ["no_delivery"] * 6


def test_gold_contracts_run_as_asset_checks(tmp_path: Path, cmapss_dir: Path) -> None:
    pipe = make_pipeline(tmp_path, cmapss_dir)
    pipe.run_days(date(2026, 1, 1), 1)
    res = (
        _defs(pipe).resolve_job_def("gold_build").execute_in_process(instance=dg.DagsterInstance.ephemeral())
    )
    assert res.success
    ev = _evaluations(res)
    for table in ("fct_flight_cycle", "ml_rul_features"):
        assert ev[(f"gold/{table}", "contract")].passed
