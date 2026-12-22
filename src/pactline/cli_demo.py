"""`pactline demo ...`: the hosted demo's snapshot (ADR-0015)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer

from pactline.demo import snapshot

EXIT_OK, EXIT_VIOLATIONS, EXIT_ERROR = 0, 1, 2
RELEASE_BASE = "https://github.com/ppohare26/pactline/releases/download/demo-snapshot/"

demo_app = typer.Typer(help="The hosted demo's snapshot (ADR-0015).", no_args_is_help=True)


@demo_app.command("snapshot")
def build_snapshot(
    workspace: Annotated[Path, typer.Option(help="A finished demo workspace (scripts/demo.sh).")] = Path(
        "data/demo"
    ),
    out: Annotated[Path, typer.Option(help="Where to write the tarball.")] = Path("dist"),
    source: Annotated[str, typer.Option(help="What built it (e.g. the workflow run URL).")] = "local build",
    pin: Annotated[
        Path | None, typer.Option(help="Also write the pin file (app/demo_snapshot.json).")
    ] = None,
    url: Annotated[
        str | None, typer.Option(help="Where it will be published; default: the demo-snapshot release.")
    ] = None,
) -> None:
    """Pack and audit a demo workspace into the snapshot tarball; print its SHA-256."""
    try:
        tarball, manifest = snapshot.build(workspace, out, source=source)
    except snapshot.SnapshotError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from exc
    digest = snapshot.sha256_of(tarball)
    doc = {"url": url or RELEASE_BASE + tarball.name, "sha256": digest, "built_at": manifest["built_at"]}
    if pin is not None:
        pin.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    typer.echo(json.dumps({**doc, "path": str(tarball), "bytes": tarball.stat().st_size}, indent=2))


@demo_app.command("verify")
def verify(
    pin: Annotated[Path, typer.Option(help="The pin file.")] = Path("app/demo_snapshot.json"),
    tarball: Annotated[Path | None, typer.Option(help="A local tarball instead of downloading.")] = None,
    dest: Annotated[Path, typer.Option(help="Where to unpack it.")] = Path("data/demo-snapshot"),
) -> None:
    """Fetch the pinned snapshot, check its SHA-256 and manifest, and unpack it (as the demo does)."""
    try:
        manifest = snapshot.fetch(snapshot.Pin.load(pin), dest, local=tarball)
    except (snapshot.SnapshotError, OSError, ValueError, KeyError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_VIOLATIONS) from exc
    typer.echo(f"ok: snapshot built {manifest['built_at']}, {len(manifest['files'])} files verified")


def register(app: typer.Typer) -> None:
    app.add_typer(demo_app, name="demo")
