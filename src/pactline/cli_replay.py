"""`pactline quarantine` and `pactline replay` (FR-09, FR-21).

    pactline quarantine                       # batches with open quarantined rows, and why
    pactline replay work_orders               # replay every open batch against the current contract
    pactline replay work_orders --batch WOX-20260103 --gold

Exit codes: 0 every replayed row now passes (or nothing was open), 1 rows are still quarantined
or the gold rebuild failed, 2 error.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Annotated

import duckdb
import typer

from pactline import logs
from pactline.config import Settings, get_settings
from pactline.contracts.loader import ContractError
from pactline.contracts.models import Severity
from pactline.engine.replay import NOTHING_TO_REPLAY
from pactline.engine.runner import EngineError
from pactline.pipelines import gold
from pactline.pipelines.core import PartitionError, Pipeline
from pactline.pipelines.recovery import quarantine_summary, replay_batches
from pactline.store.db import StoreError

EXIT_OK, EXIT_VIOLATIONS, EXIT_ERROR = 0, 1, 2


def _settings(warehouse: Path | None) -> Settings:
    settings = get_settings()
    return settings.model_copy(update={"warehouse_path": warehouse}) if warehouse else settings


def quarantine(
    table: Annotated[str | None, typer.Argument(help="Only this table.")] = None,
    show_all: Annotated[bool, typer.Option("--all", help="Include fully replayed batches.")] = False,
    warehouse: Annotated[Path | None, typer.Option(help="DuckDB file (default: settings).")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON.")] = False,
) -> None:
    """List quarantined batches: open rows, replayed rows and the rules the open rows fail."""
    pipe = Pipeline(_settings(warehouse))
    try:
        with pipe.connect() as con:
            batches = [b for b in quarantine_summary(con, table) if show_all or b.open_rows]
    except (PartitionError, duckdb.Error) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from exc
    if as_json:
        typer.echo(json.dumps([asdict(b) for b in batches], indent=1))
        raise typer.Exit(EXIT_OK)
    if not batches:
        typer.echo("no open quarantined rows")
    for b in batches:
        typer.echo(f"{b.table:<17} {b.batch_id:<16} open={b.open_rows:<6} replayed={b.replayed_rows}")
        for rule, n in b.rules.items():
            typer.echo(f"    {n:>6}  {rule}")
    raise typer.Exit(EXIT_OK)


def replay(
    table: Annotated[str, typer.Argument(help="Table to replay, e.g. work_orders.")],
    batch: Annotated[
        list[str] | None, typer.Option("--batch", help="Batch id (repeatable); default: every open batch.")
    ] = None,
    contract: Annotated[
        Path | None,
        typer.Option(help="Contract file (default: the table's contract in the contracts folder)."),
    ] = None,
    build_gold: Annotated[
        bool, typer.Option("--gold/--no-gold", help="Rebuild gold and check gold contracts afterwards.")
    ] = False,
    warehouse: Annotated[Path | None, typer.Option(help="DuckDB file (default: settings).")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON.")] = False,
) -> None:
    """Replay quarantined rows against the current contract; rows that now pass reach silver once."""
    settings = _settings(warehouse)
    logs.configure(settings.log_level)
    pipe = Pipeline(settings)
    try:
        from pactline.cli_contracts import _load_one

        chosen = _load_one(contract, settings.contracts_dir) if contract else None
        results = replay_batches(pipe, table, batch, chosen)
        gold_result = gold.build(settings) if build_gold else None
        gold_checks = gold.check_contracts(settings) if build_gold else []
    except ContractError as exc:
        typer.echo(f"error: invalid contract {exc.source}", err=True)
        raise typer.Exit(EXIT_ERROR) from exc
    except (PartitionError, EngineError, StoreError, gold.GoldBuildError, duckdb.Error, KeyError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from exc
    still = sum(r.counts.rows_quarantined for r in results)
    gold_ok = (gold_result is None or gold_result.success) and all(gold.gold_passed(r) for r in gold_checks)
    if as_json:
        payload = {
            "table": table,
            "batches": [
                {"batch_id": r.batch_id, "status": r.status, "contract_version": r.contract_version}
                | asdict(r.counts)
                for r in results
            ],
            "gold": None if gold_result is None else {"success": gold_ok, "failures": gold_result.failures},
        }
        typer.echo(json.dumps(payload, indent=1))
    else:
        if not results:
            typer.echo(f"{table}: nothing to replay")
        for r in results:
            c = r.counts
            if r.status == NOTHING_TO_REPLAY:
                typer.echo(f"{r.batch_id}: nothing to replay")
                continue
            typer.echo(
                f"{r.batch_id}: contract v{r.contract_version}  in={c.rows_in} replayed={c.rows_valid} "
                f"still_quarantined={c.rows_quarantined} deduplicated={c.rows_deduplicated}  "
                f"reconciliation: {'OK' if c.reconciled else 'MISMATCH'}"
            )
            for rr in r.rule_results:
                if rr.failed_rows:
                    label = "still failing" if rr.severity is Severity.ERROR else "warning      "
                    typer.echo(f"    {label}  {rr.key}: {rr.failed_rows} rows")
        if gold_result is not None:
            typer.echo(f"gold: {'PASS' if gold_ok else 'FAIL'} ({len(gold_result.statuses)} dbt nodes, "
                       f"{len(gold_checks)} gold contracts)")  # fmt: skip
    raise typer.Exit(EXIT_VIOLATIONS if still or not gold_ok else EXIT_OK)


def register(app: typer.Typer) -> None:
    app.command()(quarantine)
    app.command()(replay)
