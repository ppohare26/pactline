"""`pactline pipeline ...`: run the ingestion pipelines without Dagster (same code path).

    pactline pipeline run --start 2026-01-01 --days 3     # land, bronze, silver day by day, then gold
    pactline pipeline run --days 3 --fault dq06-unit-switch@2026-01-02T10
    pactline pipeline gold                                 # dbt build + gold contract checks
    pactline pipeline faults                               # the fault scenarios (DQ-04 to DQ-19)
    pactline pipeline fingerprint                          # content hashes of silver/quarantine/gold

Exit codes follow FR-21: 0 all good; 1 a batch was blocked, rows were quarantined, an SLA was
breached, or gold failed (a dbt test or a gold contract); 2 error. Logs are JSON lines on stderr
with the run id (NFR-06); the summary goes to stdout.
"""

from __future__ import annotations

import json
import uuid
from datetime import date
from typing import Annotated, Any

import typer

from pactline import logs
from pactline.config import get_settings
from pactline.pipelines import gold
from pactline.pipelines.core import DayResult, PartitionError, Pipeline, layer_fingerprints
from pactline.sources.faults import SCENARIOS, FaultError, parse
from pactline.store.db import StoreError

EXIT_OK, EXIT_VIOLATIONS, EXIT_ERROR = 0, 1, 2
COUNTS = ("rows_in", "rows_valid", "rows_quarantined", "rows_deduplicated", "rows_warned")
pipeline_app = typer.Typer(help="Run the ingestion pipelines (landing -> bronze -> silver -> gold).")


def _summarise(results: list[DayResult]) -> dict[str, Any]:
    totals: dict[str, dict[str, int]] = {}
    blocked, missing, breaches, incidents = [], [], [], []
    for day in results:
        for p in day.partitions:
            t = totals.setdefault(p.source, dict.fromkeys(("batches", *COUNTS), 0))
            t["batches"] += 1
            for k in COUNTS:
                t[k] += getattr(p.silver.counts, k)
            if p.silver.status == "blocked":
                blocked.append(p.batch_id)
            if p.silver.status == "no_delivery":
                missing.append(p.batch_id)
            breaches += [
                f"{p.batch_id} {s.id}: {s.observed} (limit {s.threshold} {s.unit})"
                for s in p.sla
                if s.breached
            ]
            incidents += [c.fingerprint for c in p.incidents]
    return {"sources": totals, "blocked_batches": blocked, "missing_batches": missing,
            "sla_breaches": breaches, "incident_candidates": len(incidents),
            "incident_fingerprints": sorted(set(incidents))}  # fmt: skip


def _gold(settings: Any) -> dict[str, Any]:
    built = gold.build(settings)
    checks = gold.check_contracts(settings)
    return {
        "success": built.success and all(gold.gold_passed(r) for r in checks),
        "dbt_nodes": len(built.statuses),
        "failures": built.failures,
        "contracts": {r.object_name: {"passed": gold.gold_passed(r), "violating_rows": r.counts.rows_quarantined,
                                      "duplicate_rows": r.counts.rows_deduplicated} for r in checks},
    }  # fmt: skip


def _print_gold(g: dict[str, Any]) -> None:
    typer.echo(f"  gold: {'PASS' if g['success'] else 'FAIL'} ({g['dbt_nodes']} dbt nodes)")
    for node, status in g["failures"].items():
        typer.echo(f"    {status}: {node}")
    for name, c in g["contracts"].items():
        state = (
            "PASS"
            if c["passed"]
            else f"FAIL ({c['violating_rows']} rows violate, {c['duplicate_rows']} duplicates)"
        )
        typer.echo(f"  gold contract {name}: {state}")


@pipeline_app.command("run")
def run(
    start: Annotated[str | None, typer.Option(help="First day (YYYY-MM-DD); default: go-live.")] = None,
    days: Annotated[int, typer.Option(min=1, help="Number of days to load.")] = 1,
    build_gold: Annotated[
        bool, typer.Option("--gold/--no-gold", help="Run dbt build and the gold contract checks afterwards.")
    ] = True,
    fault: Annotated[
        list[str] | None,
        typer.Option(
            "--fault", help="Inject a fault: ID[@START], e.g. dq06-unit-switch@2026-01-02T10 (repeatable)."
        ),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print the summary as JSON.")] = False,
) -> None:
    """Load days in incremental order: registry, work orders, weather, then 24 telemetry hours."""
    settings = get_settings()
    logs.configure(settings.log_level)
    run_id = uuid.uuid4().hex
    try:
        first = date.fromisoformat(start) if start else settings.sim_start
        faults = [parse(f, first) for f in fault or []]
        pipe = Pipeline(settings, faults=faults)
        with logs.log_context(run_id=run_id):
            results = pipe.run_days(first, days, run_id)
            gold_summary = _gold(settings) if build_gold else None
    except (PartitionError, FaultError, StoreError, ValueError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from exc
    summary = {"run_id": run_id, "start": first.isoformat(), "days": days,
               "faults": [f.id for f in faults], **_summarise(results), "gold": gold_summary}  # fmt: skip
    if as_json:
        typer.echo(json.dumps(summary, indent=1))
    else:
        typer.echo(
            f"run {run_id}: {first} + {days} day(s)"
            + (f"  faults: {', '.join(summary['faults'])}" if faults else "")
        )
        for name, t in summary["sources"].items():
            typer.echo(
                f"  {name:<17} batches={t['batches']:<5} in={t['rows_in']:<7} valid={t['rows_valid']:<7} "
                f"quarantined={t['rows_quarantined']:<5} deduplicated={t['rows_deduplicated']:<5} "
                f"warned={t['rows_warned']}"
            )
        for b in summary["blocked_batches"]:
            typer.echo(f"  blocked: {b}")
        for b in summary["missing_batches"]:
            typer.echo(f"  not delivered: {b}")
        for line in summary["sla_breaches"]:
            typer.echo(f"  SLA breached: {line}")
        if summary["incident_candidates"]:
            typer.echo(f"  incidents raised: {summary['incident_candidates']} "
                       f"({len(summary['incident_fingerprints'])} distinct asset/rule fingerprints)")  # fmt: skip
        if gold_summary is not None:
            _print_gold(gold_summary)
    quarantined = any(t["rows_quarantined"] for t in summary["sources"].values())
    failed = (
        bool(summary["blocked_batches"] or summary["sla_breaches"]) or quarantined
        or (gold_summary is not None and not gold_summary["success"])
    )  # fmt: skip
    raise typer.Exit(EXIT_VIOLATIONS if failed else EXIT_OK)


@pipeline_app.command("gold")
def gold_command(as_json: Annotated[bool, typer.Option("--json", help="Print JSON.")] = False) -> None:
    """Build gold with dbt (models and tests), then check the gold consumer contracts."""
    settings = get_settings()
    logs.configure(settings.log_level)
    try:
        g = _gold(settings)
    except (gold.GoldBuildError, StoreError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from exc
    if as_json:
        typer.echo(json.dumps(g, indent=1))
    else:
        _print_gold(g)
    raise typer.Exit(EXIT_OK if g["success"] else EXIT_VIOLATIONS)


@pipeline_app.command("faults")
def faults_command() -> None:
    """List the fault scenarios for `--fault`."""
    for s in SCENARIOS.values():
        unit = "hour" if s.source.grain.value == "hourly" else "day"
        typer.echo(f"{s.id:<22} {s.dq:<6} {s.source.name:<17} {s.partitions} {unit}(s)  {s.summary}")
        typer.echo(f"{'':<29}expect: {s.expected}")


@pipeline_app.command("fingerprint")
def fingerprint(
    layers: Annotated[str, typer.Option(help="Comma-separated schemas.")] = "silver,quarantine,gold",
) -> None:
    """Print an order-independent content hash per table (run-specific columns excluded)."""
    pipe = Pipeline(get_settings())
    with pipe.connect() as con:
        prints = layer_fingerprints(con, tuple(s.strip() for s in layers.split(",") if s.strip()))
    for table, value in prints.items():
        typer.echo(f"{table:<35} {value}")
