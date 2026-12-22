"""Pactline command-line interface.

Exit codes (FR-21): 0 = pass, 1 = violations / failed checks, 2 = usage or environment error.
`validate`, `check` and `diff` are in `pactline.cli_contracts` (Stage 3), `quarantine` and
`replay` in `pactline.cli_replay` (Stage 5); `draft` arrives in Stage 9.
"""

from __future__ import annotations

import platform
import sys
from dataclasses import dataclass
from typing import Annotated

import typer
from pydantic import ValidationError

from pactline import __version__
from pactline.config import Settings

EXIT_OK = 0
EXIT_VIOLATIONS = 1
EXIT_ERROR = 2

app = typer.Typer(
    name="pactline",
    help="Contract-driven data reliability.",
    no_args_is_help=True,
    add_completion=False,
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"pactline {__version__}")
        raise typer.Exit(EXIT_OK)


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version", callback=_version_callback, is_eager=True, help="Show the version and exit."
        ),
    ] = False,
) -> None:
    """Pactline CLI."""


@app.command()
def version() -> None:
    """Show the installed version."""
    typer.echo(f"pactline {__version__}")


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str


def _check_postgres(settings: Settings, timeout_s: int = 3) -> Check:
    import psycopg  # imported lazily: only `doctor` needs a database driver

    try:
        conninfo = settings.postgres_conninfo()
    except ValueError as exc:
        return Check("postgres", False, str(exc))
    try:
        with psycopg.connect(conninfo, connect_timeout=timeout_s) as conn:
            row = conn.execute("SHOW server_version").fetchone()
    except psycopg.Error as exc:
        first_line = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        return Check(
            "postgres", False, f"cannot connect to {settings.pg_host}:{settings.pg_port} ({first_line})"
        )
    server = row[0] if row else "unknown"
    return Check("postgres", True, f"{settings.pg_host}:{settings.pg_port}/{settings.pg_db}, server {server}")


def _check_metadata(settings: Settings) -> Check:
    from pactline.store import db

    try:
        engine = db.ready_engine(settings)
    except db.StoreError as exc:
        return Check("metadata", False, str(exc).splitlines()[0])
    return Check("metadata", True, f"{db.describe(engine.url)} at revision {db.head_revision()}")


def _check_api(url: str, timeout_s: int = 5) -> Check:
    import httpx

    target = url.rstrip("/") + "/api/v1/ready"
    try:
        r = httpx.get(target, timeout=timeout_s)
    except httpx.HTTPError as exc:
        return Check("api", False, f"{target}: {type(exc).__name__}")
    return Check("api", r.status_code == 200, f"{target}: HTTP {r.status_code}")


@app.command()
def doctor(
    skip_db: Annotated[bool, typer.Option("--skip-db", help="Do not try to reach PostgreSQL.")] = False,
    api_url: Annotated[
        str | None, typer.Option("--api-url", help="Also check a running API, e.g. http://127.0.0.1:8000.")
    ] = None,
) -> None:
    """Check that the local environment is ready."""
    try:
        settings = Settings()
    except ValidationError as exc:
        typer.echo(f"FAIL  settings: {exc.error_count()} invalid setting(s)\n{exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from exc

    py_ok = sys.version_info >= (3, 12)
    checks = [
        Check("python", py_ok, f"{platform.python_version()} ({'ok' if py_ok else 'need >= 3.12'})"),
        Check("settings", True, f"env={settings.env.value}"),
        Check(
            "contracts",
            settings.contracts_dir.is_dir() and any(settings.contracts_dir.glob("*.odcs.yaml")),
            str(settings.contracts_dir),
        ),
    ]
    if not skip_db:
        checks.append(_check_postgres(settings))
        checks.append(_check_metadata(settings))
    if api_url:
        checks.append(_check_api(api_url))

    for c in checks:
        typer.echo(f"{'PASS' if c.ok else 'FAIL'}  {c.name:<10} {c.detail}")
    failed = [c for c in checks if not c.ok]
    typer.echo(f"\n{len(checks) - len(failed)} passed, {len(failed)} failed")
    raise typer.Exit(EXIT_VIOLATIONS if failed else EXIT_OK)


from pactline import cli_contracts  # noqa: E402 - registers the contract commands on `app`

cli_contracts.register(app)

from pactline import cli_replay  # noqa: E402 - registers `pactline quarantine` and `replay`

cli_replay.register(app)

from pactline.cli_pipeline import pipeline_app  # noqa: E402 - registers `pactline pipeline ...`

app.add_typer(pipeline_app, name="pipeline")

from pactline import cli_store  # noqa: E402 - registers `db`, `contracts`, `incidents`, `lineage`, `serve`

cli_store.register(app)

from pactline import cli_ai  # noqa: E402 - registers `anomalies`, `draft` and incident summaries

cli_ai.register(app)

from pactline import cli_demo  # noqa: E402 - registers `pactline demo ...`

cli_demo.register(app)
