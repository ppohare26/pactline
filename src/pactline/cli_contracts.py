"""`pactline validate`, `check`, `diff` and `gate` (FR-21, Stage 7). Exit codes: 0 pass, 1 violations, 2 error."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

import duckdb
import typer

from pactline.config import Settings
from pactline.contracts.diff import diff_contracts
from pactline.contracts.gate import OVERRIDE_LABEL, GateError, markdown, run_gate
from pactline.contracts.gate import text as gate_text
from pactline.contracts.loader import (
    GOLD_CONTRACTS,
    ContractError,
    known_objects,
    load_contract,
    read_yaml,
    validate_paths,
)
from pactline.contracts.models import Contract
from pactline.engine.rules import CompileError
from pactline.engine.runner import Engine, EngineError, RunResult
from pactline.engine.warehouse import WarehouseError, contract_columns
from pactline.store.db import StoreError, ready_engine
from pactline.store.runs import record_run

EXIT_OK, EXIT_VIOLATIONS, EXIT_ERROR = 0, 1, 2
INPUT_TABLE = "_pl_input"
_READERS = {".parquet": "read_parquet", ".csv": "read_csv"}


def run_validate(paths: list[Path]) -> int:
    """Validate contract files or directories and print one line per file. Returns an exit code."""
    missing = [p for p in paths if not p.exists()]
    if missing:
        typer.echo(f"error: not found: {', '.join(map(str, missing))}", err=True)
        return EXIT_ERROR
    reports = validate_paths(paths)
    if not reports:
        typer.echo(f"error: no *.odcs.yaml files in {', '.join(map(str, paths))}", err=True)
        return EXIT_ERROR
    for r in reports:
        if r.contract is not None:
            c = r.contract
            cols = sum(len(o.properties) for o in c.objects)
            rules = sum(len(o.quality) for o in c.objects)
            typer.echo(
                f"PASS  {Path(r.source).name}  ({c.api_version}, v{c.version}, {cols} columns, {rules} explicit rules)"
            )
        else:
            typer.echo(f"FAIL  {Path(r.source).name}")
            for p in r.problems:
                typer.echo(f"      {p}")
    failed = sum(1 for r in reports if r.contract is None)
    typer.echo(f"\n{len(reports) - failed} passed, {failed} failed, {len(reports)} total")
    if any(r.io_error for r in reports):
        return EXIT_ERROR
    return EXIT_VIOLATIONS if failed else EXIT_OK


def _load_one(path: Path, also: Path | None = None) -> Contract:
    """Load a contract, resolving relationships against the other contracts in its directory and
    in `also` (the project's contracts directory). An old version checked out elsewhere, for
    example from git into a temporary directory, still resolves its targets (D-010)."""
    if not path.is_file():
        raise ContractError(str(path), ["file not found"])
    dirs = [path.parent] + ([also] if also is not None and also.is_dir() else [])
    others = {p.resolve() for d in dirs for p in d.glob("*.odcs.yaml") if p.resolve() != path.resolve()}
    docs = []
    for other in sorted(others):
        try:
            docs.append(read_yaml(other))
        except ContractError:
            continue  # an unreadable neighbour is reported when that file itself is validated
    return load_contract(path, known_objects(docs))


def _load_input(
    con: duckdb.DuckDBPyConnection, reader: str, data: Path, c: Contract, object_name: str | None
) -> None:
    """Load the batch file into a temp table. CSV carries no types, so declared columns are parsed
    with the contract's types (a value that does not parse fails the load); Parquet keeps its own
    types, which the schema check then compares with the contract."""
    options = ""
    if reader == "read_csv":
        header = {
            str(r[0]) for r in con.execute("DESCRIBE SELECT * FROM read_csv($p)", {"p": str(data)}).fetchall()
        }
        declared = [(n, t) for n, t in contract_columns(c.object(object_name)) if n in header]
        if declared:  # names are validated identifiers and types come from a fixed list
            options = ", types = {" + ", ".join(f"'{n}': '{t}'" for n, t in declared) + "}"
    con.execute(
        f"CREATE OR REPLACE TEMP TABLE {INPUT_TABLE} AS SELECT * FROM {reader}($p{options})", {"p": str(data)}
    )


def _print_run(r: RunResult) -> None:
    c = r.counts
    typer.echo(
        f"run {r.run_id}  {r.contract_id} v{r.contract_version}  object={r.object_name}  batch={r.batch_id}"
    )
    typer.echo(f"status: {r.status.upper()}")
    for s in r.schema_findings:
        typer.echo(f"  schema  {'BLOCK' if s.blocking else 'warn '}  {s.key}  {s.detail}")
    typer.echo(
        f"rows: in={c.rows_in} valid={c.rows_valid} quarantined={c.rows_quarantined} "
        f"deduplicated={c.rows_deduplicated} warned={c.rows_warned}"
    )
    if r.status != "blocked":
        typer.echo(f"reconciliation: {'OK' if c.reconciled else 'MISMATCH'}")
    for rr in r.rule_results:
        if rr.failed_rows or rr.note:
            note = f"  ({rr.note})" if rr.note else ""
            typer.echo(f"  rule    {rr.severity.value:<7} {rr.key}: {rr.failed_rows} rows{note}")
    for d in r.dataset_results:
        state = {True: "PASS", False: "FAIL", None: "SKIP"}[d.passed]
        detail = f"  {d.detail}" if d.detail else ""
        typer.echo(
            f"  dataset {state} {d.severity.value:<7} {d.id}: observed={d.observed} expected={d.threshold}{detail}"
        )
    typer.echo(f"time: {r.duration_s:.2f}s" + (f"  watermark: {r.watermark}" if r.watermark else ""))


def _json_default(o: Any) -> Any:
    return o.isoformat() if isinstance(o, datetime) else str(o)


def check(
    contract: Annotated[Path, typer.Argument(help="Contract file (*.odcs.yaml).")],
    data: Annotated[
        Path, typer.Argument(help="Batch file: .parquet (typed) or .csv (parsed with the contract's types).")
    ],
    object_name: Annotated[str | None, typer.Option("--object", help="Schema object (if several).")] = None,
    warehouse: Annotated[
        Path | None, typer.Option(help="DuckDB file (default: PACTLINE_WAREHOUSE_PATH).")
    ] = None,
    batch_id: Annotated[str | None, typer.Option(help="Batch id recorded on every row.")] = None,
    watermark: Annotated[
        datetime | None,
        typer.Option(help="Event-time watermark for late-arrival rules (default: from silver)."),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print the run result as JSON.")] = False,
) -> None:
    """Enforce a contract on one batch: route rows to silver or quarantine and report."""
    try:
        c = _load_one(contract)
        reader = _READERS.get(data.suffix.lower())
        if reader is None:
            raise EngineError(f"unsupported data file type {data.suffix!r} (use {', '.join(_READERS)})")
        if not data.is_file():
            raise EngineError(f"data file not found: {data}")
        settings = Settings()
        ready_engine(settings)  # the run must be recordable before any row moves
        db = warehouse or settings.warehouse_path
        db.parent.mkdir(parents=True, exist_ok=True)
        with duckdb.connect(str(db)) as con:
            con.execute(f"SET memory_limit = '{settings.duckdb_memory_limit}'")
            _load_input(con, reader, data, c, object_name)
            result = Engine(con).run(
                c, INPUT_TABLE, object_name=object_name, batch_id=batch_id, watermark=watermark
            )
        record_run(settings, result, "check")
    except ContractError as exc:
        typer.echo(f"error: invalid contract {exc.source}", err=True)
        for p in exc.problems:
            typer.echo(f"  {p}", err=True)
        raise typer.Exit(EXIT_ERROR) from exc
    except (EngineError, CompileError, WarehouseError, StoreError, KeyError, duckdb.Error) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from exc
    if as_json:
        typer.echo(json.dumps(asdict(result), default=_json_default, indent=1))
    else:
        _print_run(result)
    raise typer.Exit(EXIT_VIOLATIONS if result.has_violations else EXIT_OK)


def diff(
    old: Annotated[Path, typer.Argument(help="Old contract version.")],
    new: Annotated[Path, typer.Argument(help="New contract version.")],
    as_json: Annotated[bool, typer.Option("--json", help="Print the report as JSON.")] = False,
    contracts_dir: Annotated[
        Path | None,
        typer.Option("--contracts-dir", help="Also resolve relationship targets here (default: settings)."),
    ] = None,
) -> None:
    """Classify changes between two contract versions. Exit 1 when any change is breaking."""
    also = contracts_dir or Settings().contracts_dir
    try:
        a, b = _load_one(old, also), _load_one(new, also)
    except ContractError as exc:
        typer.echo(f"error: invalid contract {exc.source}", err=True)
        for p in exc.problems:
            typer.echo(f"  {p}", err=True)
        raise typer.Exit(EXIT_ERROR) from exc
    report = diff_contracts(a, b)
    if as_json:
        payload = {
            "old_version": report.old_version,
            "new_version": report.new_version,
            "verdict": report.verdict,
            "version_problem": report.version_problem,
            "changes": [asdict(ch) | {"label": ch.label} for ch in report.changes],
        }
        typer.echo(json.dumps(payload, indent=1))
    else:
        typer.echo(f"{a.id}: {a.version} -> {b.version}")
        for ch in report.changes:
            typer.echo(f"  {ch.bc:<12} {ch.label:<23} {ch.path}: {ch.message}")
        typer.echo(f"verdict: {report.verdict.upper()} ({len(report.changes)} changes)")
        if report.version_problem:
            typer.echo(f"version: {report.version_problem}")
    raise typer.Exit(EXIT_VIOLATIONS if report.breaking else EXIT_OK)


def default_paths(settings: Settings) -> list[Path]:
    """The source contracts folder and, when present, its consumer (gold) contracts."""
    root = Path(settings.contracts_dir)
    gold = root / GOLD_CONTRACTS
    return [root, gold] if gold.is_dir() else [root]


def register(app: typer.Typer) -> None:
    @app.command()
    def validate(
        paths: Annotated[list[Path] | None, typer.Argument(help="Contract files or directories.")] = None,
    ) -> None:
        """Validate contracts against ODCS v3.2.0, the Pactline extension schema and lint rules."""
        raise typer.Exit(run_validate(paths or default_paths(Settings())))

    app.command()(check)
    app.command()(diff)
    app.command()(gate)


def gate(
    base: Annotated[
        str, typer.Option("--base", help="Git ref to compare with (e.g. origin/main).")
    ] = "origin/main",
    label: Annotated[
        list[str] | None,
        typer.Option(
            "--label", help="A label on the pull request (repeatable); the override label approves."
        ),
    ] = None,
    report: Annotated[
        Path | None, typer.Option("--report", help="Also write the Markdown report here.")
    ] = None,
    contracts_dir: Annotated[
        str, typer.Option("--contracts-dir", help="Contracts folder, relative to the repository root.")
    ] = "contracts",
    override_label: Annotated[
        str, typer.Option("--override-label", help="Label that approves a breaking change.")
    ] = (OVERRIDE_LABEL),
    repo: Annotated[
        Path, typer.Option("--repo", help="Repository to check (default: current directory).")
    ] = Path(),
) -> None:
    """CI breaking-change gate: validate all contracts and diff the changed ones against BASE.

    Exit 0 when the change may merge, 1 when it is blocked, 2 when the gate cannot run."""
    try:
        result = run_gate(repo, base, label or [], contracts_dir, override_label)
    except GateError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from exc
    typer.echo(gate_text(result))
    if report is not None:
        report.write_text(markdown(result), encoding="utf-8")
    raise typer.Exit(EXIT_OK if result.passed else EXIT_VIOLATIONS)
