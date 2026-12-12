"""Dagster definitions: software-defined assets for every layer (ADR-0004).

    landing/<source>  ->  bronze/<source>  ->  silver/<source> + quarantine/<source>  ->  gold/* (dbt)

* Telemetry is partitioned by hour, the other sources by day, over the simulated calendar.
* Every partitioned asset uses a single-run backfill policy and processes its partitions in time
  order, so a backfill gives exactly the incremental result (FR-13, DQ-02).
* Telemetry and work orders depend on the same day's registry partition (foreign key, DQ-11).
* Warehouse writers share the `warehouse` pool and the definitions use the in-process executor:
  one writer at a time, low memory (ADR-0007).
* gold/* are the dbt models (dagster-dbt); dbt sources map to silver/* and quarantine/*, so the
  asset graph is the lineage from landing files to gold tables (FR-18 groundwork).

Load with `dagster dev -m pactline.pipelines.definitions` (see `make dagster`).
"""

import warnings
from collections.abc import Iterator, Mapping, Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import dagster as dg
from dagster_dbt import DagsterDbtTranslator, DbtCliResource, dbt_assets

from pactline.config import Settings, get_settings
from pactline.pipelines import gold
from pactline.pipelines.core import Key, Pipeline
from pactline.pipelines.specs import REGISTRY, SOURCES, TELEMETRY, WORK_ORDERS, Grain, SourceSpec

WAREHOUSE_POOL = "warehouse"
RESOURCE = "pactline"
# Retries for transient failures of a whole step (for example a held warehouse lock). HTTP
# retries for the weather API are done by its client, at most 3 (FR-12).
STEP_RETRY = dg.RetryPolicy(max_retries=2, delay=5, backoff=dg.Backoff.EXPONENTIAL)


def partitions(settings: Settings) -> dict[Grain, dg.TimeWindowPartitionsDefinition]:
    start = settings.sim_start
    end = start + timedelta(days=settings.sim_days)
    return {
        Grain.HOURLY: dg.HourlyPartitionsDefinition(
            start_date=f"{start:%Y-%m-%d}-00:00", end_date=f"{end:%Y-%m-%d}-00:00", timezone="UTC"
        ),
        Grain.DAILY: dg.DailyPartitionsDefinition(
            start_date=f"{start:%Y-%m-%d}", end_date=f"{end:%Y-%m-%d}", timezone="UTC"
        ),
    }


def parse_key(spec: SourceSpec, key: str) -> Key:
    if spec.grain is Grain.HOURLY:
        return datetime.strptime(key, "%Y-%m-%d-%H:%M")
    return date.fromisoformat(key)


def _keys(context: dg.AssetExecutionContext, spec: SourceSpec) -> list[Key]:
    return sorted(parse_key(spec, k) for k in context.partition_keys)


def _source_assets(spec: SourceSpec, parts: Mapping[Grain, dg.PartitionsDefinition]) -> list[Any]:
    part = parts[spec.grain]
    landing_key = dg.AssetKey(["landing", spec.name])
    bronze_key = dg.AssetKey(["bronze", spec.name])
    silver_key = dg.AssetKey(["silver", spec.name])
    quarantine_key = dg.AssetKey(["quarantine", spec.name])
    common: dict[str, Any] = {
        "partitions_def": part,
        "backfill_policy": dg.BackfillPolicy.single_run(),
        "required_resource_keys": {RESOURCE},
        "group_name": spec.name,
    }

    @dg.asset(key=landing_key, description=f"Raw {spec.name} files in the landing zone.", **common)
    def landing(context: dg.AssetExecutionContext) -> dg.MaterializeResult[Any]:
        pipe: Pipeline = getattr(context.resources, RESOURCE)
        files = [rel for k in _keys(context, spec) for rel in pipe.land(spec, k)]
        return dg.MaterializeResult(metadata={"files": len(files), "first": files[0] if files else ""})

    @dg.asset(
        key=bronze_key,
        deps=[landing_key],
        pool=WAREHOUSE_POOL,
        retry_policy=STEP_RETRY,
        description=f"bronze.{spec.name}: rows as received plus audit columns.",
        **common,
    )
    def bronze(context: dg.AssetExecutionContext) -> dg.MaterializeResult[Any]:
        pipe: Pipeline = getattr(context.resources, RESOURCE)
        rows = 0
        with pipe.connect() as con:
            for k in _keys(context, spec):
                rows += pipe.bronze(con, spec, k).rows
        return dg.MaterializeResult(metadata={"rows": rows})

    deps: list[dg.AssetDep] = [dg.AssetDep(bronze_key)]
    if spec.fk_snapshot:
        deps.append(
            dg.AssetDep(
                dg.AssetKey(["silver", spec.fk_snapshot]), partition_mapping=dg.TimeWindowPartitionMapping()
            )
        )

    @dg.multi_asset(
        specs=[
            dg.AssetSpec(
                silver_key, deps=deps, description=f"silver.{spec.name}: rows that passed the contract."
            ),
            dg.AssetSpec(
                quarantine_key,
                deps=[bronze_key],
                description=f"quarantine.{spec.name}: rows that failed an error rule, with rule ids.",
            ),
        ],
        name=f"enforce_{spec.name}",
        pool=WAREHOUSE_POOL,
        retry_policy=STEP_RETRY,
        **common,
    )
    def enforce(context: dg.AssetExecutionContext) -> Iterator[dg.MaterializeResult[Any]]:
        pipe: Pipeline = getattr(context.resources, RESOURCE)
        totals = dict.fromkeys(
            ("rows_in", "rows_valid", "rows_quarantined", "rows_deduplicated", "rows_warned"), 0
        )
        blocked: list[str] = []
        with pipe.connect() as con:
            for k in _keys(context, spec):
                result = pipe.silver(con, spec, k, context.run.run_id)
                for name in totals:
                    totals[name] += getattr(result.counts, name)
                if result.status == "blocked":
                    blocked.append(result.batch_id)
        # A single-run backfill covers many partitions; these are totals for the whole run.
        meta = {**totals, "partitions_in_run": len(context.partition_keys), "blocked_batches": len(blocked)}
        yield dg.MaterializeResult(asset_key=silver_key, metadata=meta)
        yield dg.MaterializeResult(asset_key=quarantine_key, metadata={"rows": totals["rows_quarantined"]})

    return [landing, bronze, enforce]


class GoldTranslator(DagsterDbtTranslator):
    """dbt models -> gold/<model>; dbt sources keep [source, table] = silver/x, quarantine/x."""

    def get_asset_key(self, dbt_resource_props: Mapping[str, Any]) -> dg.AssetKey:
        if dbt_resource_props["resource_type"] in {"model", "seed", "snapshot"}:
            return dg.AssetKey(["gold", dbt_resource_props["name"]])
        return super().get_asset_key(dbt_resource_props)

    def get_group_name(self, dbt_resource_props: Mapping[str, Any]) -> str | None:
        return "gold"


def _gold_assets(settings: Settings) -> Any:
    project = Path(settings.dbt_project_dir).resolve()
    manifest = project / "target" / "manifest.json"
    if not manifest.exists():
        gold.parse(settings)

    @dbt_assets(manifest=manifest, dagster_dbt_translator=GoldTranslator(), pool=WAREHOUSE_POOL)
    def gold_models(context: dg.AssetExecutionContext, dbt: DbtCliResource) -> Iterator[Any]:
        Pipeline(settings).ensure_tables()  # dbt sources must exist even before any load
        with gold.dbt_env(settings):
            yield from dbt.cli(["build"], context=context).stream()

    return gold_models


def build_definitions(settings: Settings | None = None, pipeline: Pipeline | None = None) -> dg.Definitions:
    # backfill_policy is marked beta in Dagster 1.13; we rely on it knowingly (single-run backfills).
    warnings.filterwarnings("ignore", message=r".*backfill_policy.*currently in beta.*")
    settings = settings or get_settings()
    pipe = pipeline or Pipeline(settings)
    parts = partitions(settings)
    assets: list[Any] = []
    for spec in SOURCES.values():
        assets.extend(_source_assets(spec, parts))
    gold_models = _gold_assets(settings)
    assets.append(gold_models)

    def job_for(name: str, specs: Sequence[SourceSpec]) -> Any:
        # Dagster infers the job's partitions from the selected assets.
        return dg.define_asset_job(name, selection=dg.AssetSelection.groups(*(s.name for s in specs)))

    daily = job_for("daily_sources", [s for s in SOURCES.values() if s.grain is Grain.DAILY])
    hourly = job_for("hourly_telemetry", [TELEMETRY])
    gold_job = dg.define_asset_job("gold_build", selection=dg.AssetSelection.groups("gold"))
    project = str(Path(settings.dbt_project_dir).resolve())
    return dg.Definitions(
        assets=assets,
        jobs=[daily, hourly, gold_job],
        schedules=[
            dg.build_schedule_from_partitioned_job(daily, hour_of_day=0, minute_of_hour=30),
            dg.build_schedule_from_partitioned_job(hourly, minute_of_hour=10),
        ],
        resources={
            RESOURCE: dg.ResourceDefinition.hardcoded_resource(pipe),
            "dbt": DbtCliResource(project_dir=project, profiles_dir=project),
        },
        executor=dg.in_process_executor,
    )


@dg.definitions
def defs() -> dg.Definitions:
    """Entry point for `dagster dev -m pactline.pipelines.definitions` (built lazily on load)."""
    return build_definitions()


__all__ = ["REGISTRY", "WORK_ORDERS", "build_definitions", "defs"]
