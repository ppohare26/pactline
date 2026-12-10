"""`pactline pipeline ...`: run the ingestion pipelines without Dagster (same code path).

    pactline pipeline run --start 2026-01-01 --days 3     # land, bronze, silver day by day, then gold
    pactline pipeline fingerprint                          # content hashes of silver/quarantine/gold

Exit codes follow FR-21: 0 all good, 1 a batch was blocked or a dbt test failed, 2 error.
Logs are JSON lines on stderr with the run id (NFR-06); the summary goes to stdout.
"""

from __future__ import annotations

import json
import uuid
from datetime import date
from typing import Annotated

import typer

from pactline import logs
from pactline.config import get_settings
from pactline.pipelines import gold
from pactline.pipelines.core import PartitionError, Pipeline, layer_fingerprints

EXIT_OK, EXIT_VIOLATIONS, EXIT_ERROR = 0, 1, 2
pipeline_app = typer.Typer(help="Run the ingestion pipelines (landing -> bronze -> silver -> gold).")


@pipeline_app.command("run")
def run(
    start: Annotated[str | None, typer.Option(help="First day (YYYY-MM-DD); default: go-live.")] = None,
    days: Annotated[int, typer.Option(min=1, help="Number of days to load.")] = 1,
    build_gold: Annotated[bool, typer.Option("--gold/--no-gold", help="Run dbt build afterwards.")] = True,
    as_json: Annotated[bool, typer.Option("--json", help="Print the summary as JSON.")] = False,
) -> None:
    """Load days in incremental order: registry, work orders, weather, then 24 telemetry hours."""
    settings = get_settings()
    logs.configure(settings.log_level)
    first = date.fromisoformat(start) if start else settings.sim_start
    run_id = uuid.uuid4().hex
    pipe = Pipeline(settings)
    try:
        with logs.log_context(run_id=run_id):
            results = pipe.run_days(first, days, run_id)
            gold_result = gold.build(settings) if build_gold else None
    except (PartitionError, ValueError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from exc
    totals: dict[str, dict[str, int]] = {}
    blocked: list[str] = []
    for day in results:
        for p in day.partitions:
            t = totals.setdefault(
                p.source,
                dict.fromkeys(
                    (
                        "batches",
                        "rows_in",
                        "rows_valid",
                        "rows_quarantined",
                        "rows_deduplicated",
                        "rows_warned",
                    ),
                    0,
                ),
            )
            t["batches"] += 1
            for k in ("rows_in", "rows_valid", "rows_quarantined", "rows_deduplicated", "rows_warned"):
                t[k] += getattr(p.silver.counts, k)
            if p.silver.status == "blocked":
                blocked.append(p.batch_id)
    gold_failures = gold_result.failures if gold_result else {}
    summary = {
        "run_id": run_id,
        "start": first.isoformat(),
        "days": days,
        "sources": totals,
        "blocked_batches": blocked,
        "gold": None if gold_result is None else {"success": gold_result.success, "failures": gold_failures},
    }
    if as_json:
        typer.echo(json.dumps(summary, indent=1))
    else:
        typer.echo(f"run {run_id}: {first} + {days} day(s)")
        for name, t in totals.items():
            typer.echo(
                f"  {name:<17} batches={t['batches']:<5} in={t['rows_in']:<7} valid={t['rows_valid']:<7} "
                f"quarantined={t['rows_quarantined']:<5} deduplicated={t['rows_deduplicated']:<5} "
                f"warned={t['rows_warned']}"
            )
        if gold_result is not None:
            typer.echo(
                f"  gold: {'PASS' if gold_result.success else 'FAIL'} ({len(gold_result.statuses)} dbt nodes)"
            )
            for node, status in gold_failures.items():
                typer.echo(f"    {status}: {node}")
        for b in blocked:
            typer.echo(f"  blocked: {b}")
    failed = bool(blocked) or (gold_result is not None and not gold_result.success)
    raise typer.Exit(EXIT_VIOLATIONS if failed else EXIT_OK)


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
