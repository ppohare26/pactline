"""Metadata store commands (Stage 6).

    pactline db upgrade                     # migrate the store; give the app roles their passwords
    pactline contracts publish [PATHS...]   # register contract versions (default: contracts folder)
    pactline incidents list [--all]
    pactline incidents ack ID | resolve ID [--root-cause TEXT]
    pactline lineage refresh | show ASSET
    pactline serve                          # the REST API on PACTLINE_API_HOST:PACTLINE_API_PORT

Exit codes: 0 ok, 1 refused (e.g. a changed version, an invalid transition), 2 error.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import typer
from sqlalchemy import select

from pactline.config import Settings, get_settings
from pactline.contracts.loader import (
    CONTRACT_GLOB,
    ContractError,
    ValidationReport,
    read_yaml,
    validate_document,
)
from pactline.contracts.registry import RegistryError
from pactline.store import db, incidents, lineage, registry
from pactline.store.db import Role, StoreError, session
from pactline.store.incidents import IncidentError
from pactline.store.models import Incident

EXIT_OK, EXIT_VIOLATIONS, EXIT_ERROR = 0, 1, 2

db_app = typer.Typer(help="Metadata store schema.", no_args_is_help=True)
contracts_app = typer.Typer(help="Contract registry in the metadata store.", no_args_is_help=True)
incidents_app = typer.Typer(help="Incidents (FR-17).", no_args_is_help=True)
lineage_app = typer.Typer(help="Asset lineage (FR-18).", no_args_is_help=True)


def _fail(exc: Exception) -> typer.Exit:
    typer.echo(f"error: {exc}", err=True)
    return typer.Exit(EXIT_ERROR)


# ---------------------------------------------------------------- db
def set_role_passwords(settings: Settings) -> list[str]:
    """Give the least-privilege roles a login with the passwords from settings (PostgreSQL)."""
    from psycopg import sql

    roles = [(db.APP_ROLE, settings.pg_app_password), (db.READONLY_ROLE, settings.pg_readonly_password)]
    done = []
    engine = db.engine_for(db.metadata_url(settings, Role.MIGRATOR))
    with engine.begin() as con:
        raw = con.connection.driver_connection
        if raw is None:  # pragma: no cover - an open connection always has one
            raise StoreError("no driver connection")
        with raw.cursor() as cur:
            for role, password in roles:
                if password is None:
                    continue
                cur.execute(
                    sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(password.get_secret_value())
                    )
                )
                done.append(role)
    return done


@db_app.command("upgrade")
def upgrade() -> None:
    """Migrate the store to the newest schema (as the migrator) and enable the app roles."""
    settings = get_settings()
    try:
        url = db.metadata_url(settings, Role.MIGRATOR)
        db.upgrade(url)
        roles = [] if db.is_sqlite(url) else set_role_passwords(settings)
    except StoreError as exc:
        raise _fail(exc) from exc
    except Exception as exc:
        raise _fail(
            RuntimeError(f"cannot migrate {db.describe(db.metadata_url(settings, Role.MIGRATOR))}: {exc}")
        ) from exc
    typer.echo(f"metadata store {db.describe(url)} at revision {db.head_revision()}")
    for role in roles:
        typer.echo(f"  login enabled for {role}")


@db_app.command("current")
def current() -> None:
    """Show the store's revision and the newest one this code knows."""
    settings = get_settings()
    try:
        url = db.metadata_url(settings)
        rev = db.current_revision(db.engine_for(url))
    except Exception as exc:
        raise _fail(exc) from exc
    head = db.head_revision()
    typer.echo(f"{db.describe(url)}: revision {rev or 'none'} (newest {head})")
    raise typer.Exit(EXIT_OK if rev == head else EXIT_VIOLATIONS)


# ---------------------------------------------------------------- contracts
@contracts_app.command("publish")
def publish(
    paths: Annotated[list[Path] | None, typer.Argument(help="Contract files or folders.")] = None,
    source_ref: Annotated[str | None, typer.Option(help="Where the change came from, e.g. a commit.")] = None,
) -> None:
    """Register contract versions in the store. A version already registered with other content
    is refused: publish a new version."""
    from pactline.cli_contracts import default_paths

    settings = get_settings()
    files: list[Path] = []
    for p in paths or default_paths(settings):
        files += sorted(p.glob(CONTRACT_GLOB)) if p.is_dir() else [p]
    refused = 0
    try:
        db.ready_engine(settings)
        with session(settings) as s:
            docs: dict[Path, dict[str, Any]] = {}
            reports: list[ValidationReport] = []
            for f in files:
                try:
                    docs[f] = read_yaml(f)
                except ContractError as exc:
                    reports.append(ValidationReport(str(f), exc.problems, io_error=True))
            # Relationships resolve against these files and every contract already registered.
            known = registry.registered_known(s, *docs.values())
            reports += [validate_document(doc, str(f), known, f) for f, doc in docs.items()]
    except StoreError as exc:
        raise _fail(exc) from exc
    for report in reports:
        path = Path(report.source)
        if report.contract is None:
            typer.echo(f"invalid   {path}: {'; '.join(report.problems[:3])}", err=True)
            refused += 1
            continue
        try:
            with session(settings) as s:
                done = registry.publish(s, report.contract, path.read_text(encoding="utf-8"),
                                        created_by="cli", source_ref=source_ref)  # fmt: skip
        except RegistryError as exc:
            typer.echo(f"refused   {path.name}: {exc}", err=True)
            refused += 1
            continue
        state = "published" if done.created else "unchanged"
        extra = f"  rules={done.rules}" if done.created else ""
        extra += f"  diff: {done.verdict}" if done.verdict else ""
        typer.echo(f"{state:<9} {done.odcs_id} {done.version}{extra}")
    raise typer.Exit(EXIT_VIOLATIONS if refused else EXIT_OK)


# ---------------------------------------------------------------- incidents
def _incident_dict(i: Incident) -> dict[str, Any]:
    return {"id": i.id, "status": i.status, "severity": i.severity, "asset": i.asset_key, "rule": i.rule_key,
            "occurrences": i.occurrences, "opened_at": i.opened_at.isoformat(),
            "last_seen_at": i.last_seen_at.isoformat(), "root_cause": i.root_cause}  # fmt: skip


@incidents_app.command("list")
def list_incidents(
    show_all: Annotated[bool, typer.Option("--all", help="Include resolved incidents.")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON.")] = False,
) -> None:
    """Open and acknowledged incidents, newest first."""
    try:
        with session(get_settings()) as s:
            q = select(Incident).order_by(Incident.last_seen_at.desc(), Incident.id.desc())
            if not show_all:
                q = q.where(Incident.status != "resolved")
            rows = [_incident_dict(i) for i in s.scalars(q)]
    except StoreError as exc:
        raise _fail(exc) from exc
    if as_json:
        typer.echo(json.dumps(rows, indent=1))
        raise typer.Exit(EXIT_OK)
    if not rows:
        typer.echo("no incidents")
    for r in rows:
        typer.echo(f"#{r['id']:<4} {r['status']:<12} {r['severity']:<8} x{r['occurrences']:<4} "
                   f"{r['asset']}  {r['rule']}")  # fmt: skip
    raise typer.Exit(EXIT_OK)


def _change(incident_id: int, status: str, root_cause: str | None) -> None:
    try:
        with session(get_settings()) as s:
            i = incidents.change(s, incident_id, status, root_cause, actor="cli")
            typer.echo(f"incident #{i.id} is {i.status}")
    except IncidentError as exc:
        typer.echo(f"refused: {exc}", err=True)
        raise typer.Exit(EXIT_VIOLATIONS if exc.code == "invalid_transition" else EXIT_ERROR) from exc
    except StoreError as exc:
        raise _fail(exc) from exc


@incidents_app.command("ack")
def ack(incident_id: Annotated[int, typer.Argument(help="Incident id.")]) -> None:
    """Acknowledge an open incident."""
    _change(incident_id, "acknowledged", None)


@incidents_app.command("resolve")
def resolve(
    incident_id: Annotated[int, typer.Argument(help="Incident id.")],
    root_cause: Annotated[str | None, typer.Option(help="What caused it.")] = None,
) -> None:
    """Resolve an open or acknowledged incident."""
    _change(incident_id, "resolved", root_cause)


# ---------------------------------------------------------------- lineage
@lineage_app.command("refresh")
def refresh() -> None:
    """Store the Dagster asset graph's edges (needs the dbt manifest: `make gold` or `dbt parse`)."""
    settings = get_settings()
    try:
        edges = lineage.graph_edges(settings)
        with session(settings) as s:
            n = lineage.replace_edges(s, edges)
    except StoreError as exc:
        raise _fail(exc) from exc
    typer.echo(f"lineage: {n} edges")


@lineage_app.command("show")
def show(asset: Annotated[str, typer.Argument(help="Asset key, e.g. silver/engine_telemetry.")]) -> None:
    """Upstream and downstream assets of ASSET."""
    try:
        with session(get_settings()) as s:
            up, down = lineage.walk(s, asset, "upstream"), lineage.walk(s, asset, "downstream")
    except StoreError as exc:
        raise _fail(exc) from exc
    if not up and not down:
        typer.echo(f"{asset}: no lineage (unknown asset, or run `pactline lineage refresh`)")
        raise typer.Exit(EXIT_VIOLATIONS)
    for label, items in (("upstream", up), ("downstream", down)):
        typer.echo(f"{label}:")
        for a, d in items:
            typer.echo(f"  {'  ' * (d - 1)}{a}")
    raise typer.Exit(EXIT_OK)


# ---------------------------------------------------------------- serve
def serve(
    host: Annotated[str | None, typer.Option(help="Bind address (default: PACTLINE_API_HOST).")] = None,
    port: Annotated[int | None, typer.Option(help="Port (default: PACTLINE_API_PORT).")] = None,
) -> None:
    """Run the REST API (docs at /docs)."""
    import uvicorn

    from pactline.api.app import create_app

    settings = get_settings()
    uvicorn.run(create_app(settings), host=host or settings.api_host, port=port or settings.api_port,
                log_level=settings.log_level.lower())  # fmt: skip


def register(app: typer.Typer) -> None:
    app.add_typer(db_app, name="db")
    app.add_typer(contracts_app, name="contracts")
    app.add_typer(incidents_app, name="incidents")
    app.add_typer(lineage_app, name="lineage")
    app.command()(serve)
