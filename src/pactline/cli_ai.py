"""Stage 9 commands: anomaly study (FR-16), incident summaries (FR-20), contract drafting (FR-04).

    pactline anomalies study --days 182          # false-positive rate on clean history (T-MON-005)
    pactline ai eval --models qwen3:4b,phi4-mini # summary models on the labelled set (T-AI-003)
    pactline incidents summarize 12              # ask the local model; template if it cannot answer
    pactline draft data/sample.parquet --object pump_readings   # contract draft (FR-04)
    pactline experiment rul --days 60            # does enforcement help a model? (FR-25)

Exit codes: 0 ok, 1 a check failed (e.g. a draft that does not validate), 2 error.
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
from datetime import date
from pathlib import Path
from typing import Annotated

import duckdb
import typer

from pactline.ai import draft as drafting
from pactline.ai import evaluation, ollama, rul
from pactline.ai import service as summaries
from pactline.ai.summary import ModelError
from pactline.cli_store import incidents_app
from pactline.config import get_settings
from pactline.contracts.loader import ContractError, load_contracts, validate_document
from pactline.monitoring.study import clean_series, replay_series, report_markdown
from pactline.store.anomalies import AnomalyConfig
from pactline.store.db import StoreError

EXIT_OK, EXIT_VIOLATIONS, EXIT_ERROR = 0, 1, 2
OBJECT_NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")

anomalies_app = typer.Typer(help="Anomaly detection (FR-16).", no_args_is_help=True)
ai_app = typer.Typer(help="Incident summaries: evaluation (FR-20).", no_args_is_help=True)
experiment_app = typer.Typer(help="Experiments (FR-25).", no_args_is_help=True)
EVAL_SET = Path("evaluation/ai/incidents.json")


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


@ai_app.command("eval")
def ai_eval(
    models: Annotated[
        str | None, typer.Option(help="Comma-separated Ollama models (default: settings).")
    ] = None,
    eval_set: Annotated[Path, typer.Option("--set", help="Labelled incident set.")] = EVAL_SET,
    limit: Annotated[int | None, typer.Option(min=1, help="Only the first N items.")] = None,
    out: Annotated[Path | None, typer.Option(help="Also write the Markdown table here.")] = None,
    outputs: Annotated[
        Path | None, typer.Option(help="Write every summary (kept and dropped claims) as JSON.")
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON.")] = False,
) -> None:
    """Score summary models on the labelled incidents: grounded-claim rate, recall, latency."""
    settings = get_settings()
    try:
        items = evaluation.load_set(eval_set)[:limit]
    except (OSError, ValueError, KeyError) as exc:
        typer.echo(f"error: cannot read {eval_set}: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from exc
    names = [m.strip() for m in (models or settings.ai_model).split(",") if m.strip()]
    scores, raw = [], {}
    for name in names:
        chat = ollama.OllamaChat(settings.ollama_url, name, settings.ai_timeout_s, settings.ai_keep_alive)
        if not chat.available():
            typer.echo(
                f"error: model {name} is not available at {settings.ollama_url} (ollama pull {name})",
                err=True,
            )
            raise typer.Exit(EXIT_ERROR)
        score = evaluation.evaluate(items, name, chat, progress=lambda m: typer.echo(m, err=True))
        scores.append(score.as_dict())
        raw[name] = score.outputs
    template = evaluation.template_score(items)
    table = evaluation.report_markdown(scores, template, len(items))
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(table, encoding="utf-8")
    if outputs is not None:
        outputs.parent.mkdir(parents=True, exist_ok=True)
        outputs.write_text(
            json.dumps({"scores": scores, "template": template, "outputs": raw}, indent=1) + "\n"
        )
    typer.echo(json.dumps({"scores": scores, "template": template}, indent=1) if as_json else table)


@incidents_app.command("summarize")
def summarize_incident(
    incident_id: Annotated[int, typer.Argument(help="Incident id.")],
    model: Annotated[str | None, typer.Option(help="Ollama model (default: settings).")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON.")] = False,
) -> None:
    """Summarise an incident from its metadata with the local model (FR-20). A grounded summary is
    stored on the incident; otherwise the template is shown with the reason."""
    settings = get_settings()
    name = model or settings.ai_model
    try:
        out = summaries.generate(settings, incident_id, ollama.from_settings(settings, name), name)
    except (summaries.IncidentNotFoundError, StoreError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from exc
    if as_json:
        typer.echo(json.dumps(out, indent=1, default=str))
        raise typer.Exit(EXIT_OK)
    who = f"model {out['model']}" if out["source"] == "model" else f"template ({out['fallback_reason']})"
    typer.echo(f"incident #{incident_id} summary by {who}:")
    for claim in out["claims"]:
        cited = ", ".join(c["field"] for c in claim["cites"])
        typer.echo(f"- {claim['text']}\n    cites: {cited}")
    if out["dropped_claims"]:
        typer.echo(f"({out['dropped_claims']} model claim(s) dropped: not grounded in the facts)")


def draft(
    data: Annotated[Path, typer.Argument(help="A .parquet, .csv or .json file to profile.")],
    object_name: Annotated[str, typer.Option("--object", help="Object (table) name in the contract.")],
    out: Annotated[
        Path | None, typer.Option(help="Where to write the draft (default: drafts/<object>.odcs.yaml).")
    ] = None,
    margin: Annotated[
        float, typer.Option(min=0, max=10, help="Range margin, as a share of the observed span.")
    ] = 0.1,
    describe: Annotated[bool, typer.Option(help="Ask the local model for column descriptions.")] = False,
    model: Annotated[
        str | None, typer.Option(help="Ollama model for --describe (default: settings).")
    ] = None,
) -> None:
    """Draft a contract from a data file (FR-04). The draft has status `draft`: it is written to
    drafts/, never to contracts/, and the registry refuses it until a person reviews it."""
    settings = get_settings()
    if not OBJECT_NAME.match(object_name):
        typer.echo("error: --object must be lower_snake_case", err=True)
        raise typer.Exit(EXIT_ERROR)
    try:
        doc = drafting.draft_contract(drafting.profile(data), object_name, data.name, margin)
    except (drafting.DraftError, duckdb.Error) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from exc
    if describe:
        name = model or settings.ai_model
        chat = ollama.from_settings(settings, name)
        try:
            if chat is None:
                raise ModelError("AI is turned off")
            typer.echo(
                f"{drafting.describe_columns(doc, chat)} column descriptions suggested by {name}", err=True
            )
        except ModelError as exc:
            typer.echo(f"warning: no model descriptions ({exc}); the draft has the profile only", err=True)
    report = validate_document(json.loads(json.dumps(doc, default=str)), "draft")
    target = out or Path("drafts") / f"{object_name}.odcs.yaml"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(drafting.to_yaml(doc), encoding="utf-8")
    props = doc["schema"][0]["properties"]
    typer.echo(f"draft     {target}: {len(props)} properties, status draft (review before use)")
    if report.contract is None:
        typer.echo("invalid   the draft does not validate: " + "; ".join(report.problems[:3]), err=True)
        raise typer.Exit(EXIT_VIOLATIONS)
    raise typer.Exit(EXIT_OK)


@experiment_app.command("rul")
def experiment_rul(
    days: Annotated[int, typer.Option(min=8, max=366, help="Simulated days per arm.")] = 60,
    seeds: Annotated[int, typer.Option(min=1, max=20, help="Model seeds (0..N-1).")] = 5,
    work: Annotated[
        Path, typer.Option(help="Scratch folder for the three arms (replaced on each run).")
    ] = Path("data/experiment/rul"),
    out: Annotated[Path | None, typer.Option(help="Also write the Markdown report here.")] = None,
    out_json: Annotated[Path | None, typer.Option(help="Also write the full result as JSON.")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON.")] = False,
) -> None:
    """Train an RUL model on clean, enforced and unenforced data and compare test error."""
    if importlib.util.find_spec("sklearn") is None:  # a dev dependency, not a runtime one
        typer.echo("error: the experiment needs scikit-learn (uv sync --group dev)", err=True)
        raise typer.Exit(EXIT_ERROR)
    settings = get_settings()
    if not (settings.cmapss_dir / "train_FD001.txt").exists():
        typer.echo(f"error: no C-MAPSS data in {settings.cmapss_dir} (run `make data` first)", err=True)
        raise typer.Exit(EXIT_ERROR)
    if work.exists():
        foreign = sorted(p.name for p in work.iterdir() if p.name not in rul.ARMS)
        if foreign:  # never delete a folder this command did not make
            typer.echo(f"error: {work} holds files that are not experiment arms: {foreign[:3]}", err=True)
            raise typer.Exit(EXIT_ERROR)
        shutil.rmtree(work)
    config = rul.ExperimentConfig(days=days, model_seeds=tuple(range(seeds)))
    try:
        result = rul.run(settings, work, config, progress=lambda m: typer.echo(m, err=True))
    except (rul.ExperimentError, StoreError, OSError, duckdb.Error) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from exc
    report = rul.report_markdown(result)
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(report, encoding="utf-8")
    if out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    typer.echo(json.dumps(result, indent=1) if as_json else report)


def register(app: typer.Typer) -> None:
    app.command("draft")(draft)
    app.add_typer(anomalies_app, name="anomalies")
    app.add_typer(ai_app, name="ai")
    app.add_typer(experiment_app, name="experiment")
