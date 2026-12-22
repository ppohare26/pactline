"""The demo snapshot (ADR-0015): the metadata store, warehouse and contracts of one demo run, packed
into a tarball with a manifest, published as a release asset, pinned by SHA-256 in the repository
(`app/demo_snapshot.json`) and unpacked by the hosted demo at startup.

* `build` packs a demo workspace (from `scripts/demo.sh` plus a fault left open) and audits it: no
  absolute local paths, no secrets in the manifest, only the expected files.
* `fetch` downloads the asset, refuses it unless its SHA-256 matches the pin, and unpacks it with
  the tarfile "data" filter (no links out, no absolute paths, no devices).
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import sqlite3
import tarfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from pactline import __version__

ASSET = "pactline-demo-snapshot.tar.gz"  # the downloaded file's local name
METADATA = "metadata.sqlite"
WAREHOUSE = "warehouse/pactline.duckdb"
CONTRACTS = "contracts"
MANIFEST = "manifest.json"
MAX_BYTES = 200 * 1024 * 1024  # a snapshot is ~3 MB; anything near this is not one
# Paths that would show where the snapshot was built (CI runner, a laptop, a temp folder).
LOCAL_PATH = re.compile(
    rb"/(?:Users|home|private/var|private/tmp|tmp|var/folders|runner|github/workspace)/[\w.-]"
)


class SnapshotError(RuntimeError):
    """The snapshot is missing, does not match its pin, or does not pass the audit."""


@dataclass(frozen=True)
class Pin:
    """Where the hosted demo gets its snapshot, and the SHA-256 it must have."""

    url: str
    sha256: str
    built_at: str

    @classmethod
    def load(cls, path: Path) -> Pin:
        doc = json.loads(path.read_text())
        sha = str(doc["sha256"]).lower()
        if not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise SnapshotError(f"{path}: sha256 is not a SHA-256 hex digest")
        if not str(doc["url"]).startswith("https://"):
            raise SnapshotError(f"{path}: the snapshot URL must be https")
        return cls(url=str(doc["url"]), sha256=sha, built_at=str(doc["built_at"]))


def asset_name(built_at: datetime) -> str:
    """One release asset per build, e.g. `pactline-demo-snapshot-20261222T164450Z.tar.gz`. A new
    build never replaces the asset the live demo is pinned to, so the demo switches exactly when the
    new pin is merged (D-052)."""
    return f"pactline-demo-snapshot-{built_at.astimezone(UTC):%Y%m%dT%H%M%SZ}.tar.gz"


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _files(workspace: Path) -> list[Path]:
    """The snapshot's files, relative to the workspace, in a stable order."""
    for required in (METADATA, WAREHOUSE):
        if not (workspace / required).is_file():
            raise SnapshotError(f"{workspace / required} is missing: run the demo first")
    contracts = sorted(p.relative_to(workspace) for p in (workspace / CONTRACTS).glob("*.odcs.yaml"))
    if not contracts:
        raise SnapshotError(f"no contracts in {workspace / CONTRACTS}")
    return [Path(METADATA), Path(WAREHOUSE), *contracts]


def audit(workspace: Path, files: list[Path]) -> None:
    """Refuse a snapshot that would publish a local path, or a model-written summary (the hosted
    demo shows template summaries only, ADR-0015)."""
    with sqlite3.connect(f"file:{workspace / METADATA}?mode=ro", uri=True) as con:
        (stored,) = con.execute("SELECT count(*) FROM incident WHERE ai_summary IS NOT NULL").fetchone()
    if stored:
        raise SnapshotError(
            f"{stored} incident(s) carry a stored model summary; the demo shows templates only"
        )
    for rel in files:
        data = (workspace / rel).read_bytes()
        hit = LOCAL_PATH.search(data)
        if hit:
            raise SnapshotError(f"{rel} contains a local path ({hit.group().decode(errors='replace')}...)")


def build(
    workspace: Path, out_dir: Path, *, source: str, now: datetime | None = None
) -> tuple[Path, dict[str, Any]]:
    """Pack `workspace` into `out_dir/asset_name(built_at)`; returns the tarball and its manifest."""
    files = _files(workspace)
    audit(workspace, files)
    built_at = (now or datetime.now(UTC)).replace(microsecond=0)
    manifest: dict[str, Any] = {
        "built_at": built_at.isoformat().replace("+00:00", "Z"),
        "pactline_version": __version__,
        "source": source,  # what made it, e.g. the workflow run; never a local path
        "summaries": "template",  # the hosted demo has no model (ADR-0015)
        "files": {str(rel): sha256_of(workspace / rel) for rel in files},
    }
    if LOCAL_PATH.search(source.encode()):
        raise SnapshotError("the source must not be a local path")
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / asset_name(built_at)
    mtime = int(built_at.timestamp())
    with tarfile.open(target, "w:gz") as tar:
        for rel in files:
            info = tar.gettarinfo(str(workspace / rel), arcname=str(rel))
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.mtime = mtime
            info.mode = 0o644
            with (workspace / rel).open("rb") as f:
                tar.addfile(info, f)
        blob = json.dumps(manifest, indent=2, sort_keys=True).encode()
        info = tarfile.TarInfo(MANIFEST)
        info.size, info.mtime, info.mode = len(blob), mtime, 0o644
        tar.addfile(info, io.BytesIO(blob))
    return target, manifest


def extract(tarball: Path, dest: Path) -> dict[str, Any]:
    """Unpack a verified snapshot into `dest` and check every file against the manifest."""
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tarball, "r:gz") as tar:
        names = tar.getnames()
        if MANIFEST not in names:
            raise SnapshotError("the snapshot has no manifest")
        tar.extractall(dest, filter="data")  # refuses links out, absolute paths and devices
    manifest: dict[str, Any] = json.loads((dest / MANIFEST).read_text())
    expected = set(manifest["files"]) | {MANIFEST}
    if set(names) != expected:
        raise SnapshotError(f"unexpected files in the snapshot: {sorted(set(names) ^ expected)}")
    for rel, digest in manifest["files"].items():
        if sha256_of(dest / rel) != digest:
            raise SnapshotError(f"{rel} does not match the manifest")
    return manifest


def fetch(pin: Pin, dest: Path, *, local: Path | None = None, timeout_s: float = 60.0) -> dict[str, Any]:
    """Get the pinned snapshot (downloaded, or `local` for tests and offline runs), refuse it unless
    its SHA-256 matches the pin, and unpack it into `dest`. Returns the manifest."""
    dest.mkdir(parents=True, exist_ok=True)
    tarball = dest / ASSET
    if local is not None:
        tarball = local
    else:
        with httpx.stream("GET", pin.url, follow_redirects=True, timeout=timeout_s) as resp:
            resp.raise_for_status()
            size = 0
            with tarball.open("wb") as f:
                for chunk in resp.iter_bytes():
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise SnapshotError("the snapshot is larger than any real one; refusing it")
                    f.write(chunk)
    got = sha256_of(tarball)
    if got != pin.sha256:
        raise SnapshotError(f"the snapshot's SHA-256 is {got}, the pin says {pin.sha256}; refusing it")
    return extract(tarball, dest / "snapshot")
