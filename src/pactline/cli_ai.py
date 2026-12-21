"""Stage 9 commands: anomaly study (FR-16), incident summaries (FR-20), contract drafting (FR-04).

    pactline anomalies study --days 182          # false-positive rate on clean history (T-MON-005)

Exit codes: 0 ok, 1 a check failed (e.g. a draft that does not validate), 2 error.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Annotated

import duckdb
import typer

from pactline.config import get_settings
from pactline.contracts.loader import ContractError, load_contracts
from pactline.monitoring.study import clean_series, replay_series, report_markdown
from pactline.store.anomalies import AnomalyConfig

EXIT_OK, EXIT_VIOLATIONS, EXIT_ERROR = 0, 1, 2

anomalies_app = typer.Typer(help="Anomaly detection (FR-16).", no_args_is_help=True)


@anomalies_app.command("study")
def study(
    days: Annotated[int, typer.Option(min=1, max=366, help="Days of clean history.")] = 182,
    seed: Annotated[int | None, typer.Option(help="Simulation seed (default: settings).")] = None,
    k: Annotated[float | None, typer.Option(help="MAD multiplier (default: settings).")] = None,
    window: Annotated[int | None, typer.Option(help="Baseline batches (default: settings).")] = None,
    min_history: Annotated[
        int | None, typer.Option(help="Batches before judging (default: settings).")
    ] = None,
    out: Annotated[Path | None, typer.Option(help="Also write the Markdown report here.")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON.")] = False,
) -> None:
    """Measure the false-positive rate of anomaly detection on clean simulated telemetry."""
    settings = get_settings()
    config = AnomalyConfig(
        k if k is not None else settings.anomaly_k,
        window if window is not None else settings.anomaly_window,
        min_history if min_history is not None else settings.anomaly_min_history,
    )
    seed = settings.sim_seed if seed is None else seed
    try:
        obj = load_contracts(settings.contracts_dir)["engine_telemetry"].object("engine_telemetry")
        series = clean_series(settings.cmapss_dir, obj, date(2026, 1, 1), days, seed)
    except (ContractError, KeyError, OSError, duckdb.Error) as exc:  # DuckDB: no C-MAPSS files
        typer.echo(f"error: {exc} (run `make data` first?)", err=True)
        raise typer.Exit(EXIT_ERROR) from exc
    result = replay_series(series, config)
    report = report_markdown(result, days, seed)
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(report, encoding="utf-8")
    typer.echo(json.dumps(result.as_dict(), indent=1) if as_json else report)


def register(app: typer.Typer) -> None:
    app.add_typer(anomalies_app, name="anomalies")
