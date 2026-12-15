"""Landing zone for raw source files, always accessed through fsspec (ADR-0005).

`file://` is the default (`data/landing`, git-ignored). Any fsspec URL works, so an S3-compatible
store can replace it by configuration; tests use `memory://` to prove the code does not assume a
local disk. Writes go to a temporary name first and are then moved into place, so a reader never
sees a half-written file (NFR-05).
"""

from __future__ import annotations

import contextlib
import tempfile
import uuid
from collections.abc import Iterator
from pathlib import Path

import duckdb
import fsspec
from fsspec.implementations.local import LocalFileSystem


class Landing:
    def __init__(self, url: str) -> None:
        fs, root = fsspec.core.url_to_fs(url)
        self.fs: fsspec.AbstractFileSystem = fs
        self.root = str(root).rstrip("/")
        self.url = url

    @property
    def is_local(self) -> bool:
        return isinstance(self.fs, LocalFileSystem)

    def path(self, rel: str) -> str:
        if rel.startswith("/") or ".." in rel.split("/"):
            raise ValueError(f"landing paths are relative and stay inside the root: {rel!r}")
        return f"{self.root}/{rel}"

    def exists(self, rel: str) -> bool:
        return bool(self.fs.exists(self.path(rel)))

    def write_bytes(self, rel: str, data: bytes) -> None:
        target = self.path(rel)
        parent = target.rsplit("/", 1)[0]
        self.fs.makedirs(parent, exist_ok=True)
        tmp = f"{parent}/.tmp-{uuid.uuid4().hex}"
        self.fs.pipe_file(tmp, data)
        self.fs.mv(tmp, target)

    def remove(self, rel: str) -> None:
        """Delete one landed file if it exists (a rerun of a partition that was not delivered)."""
        target = self.path(rel)
        if self.fs.exists(target):
            self.fs.rm_file(target)

    def read_bytes(self, rel: str) -> bytes:
        data = self.fs.cat_file(self.path(rel))
        return bytes(data)

    def files(self, prefix: str) -> list[str]:
        """Relative paths of the files directly under `prefix`, sorted; temporary files excluded."""
        base = self.path(prefix)
        if not self.fs.exists(base):
            return []
        out = []
        for full in self.fs.ls(base, detail=False):
            name = str(full).rstrip("/").rsplit("/", 1)[-1]
            if not name.startswith(".tmp-"):
                out.append(f"{prefix.rstrip('/')}/{name}")
        return sorted(out)

    @contextlib.contextmanager
    def local_copies(self, rels: list[str]) -> Iterator[list[str]]:
        """Paths DuckDB can read for `rels`: the files themselves when local, temporary copies
        otherwise (removed afterwards)."""
        if self.is_local:
            yield [self.path(r) for r in rels]
            return
        with tempfile.TemporaryDirectory(prefix="pactline-landing-") as tmp:
            paths = []
            for i, rel in enumerate(rels):
                local = Path(tmp) / f"{i:04d}-{rel.rsplit('/', 1)[-1]}"
                local.write_bytes(self.read_bytes(rel))
                paths.append(local.as_posix())
            yield paths


def parquet_bytes(con: duckdb.DuckDBPyConnection, select_sql: str, params: dict[str, object]) -> bytes:
    """Render a query as Parquet bytes. Same rows in the same order give the same bytes for a given
    DuckDB version (T-PIPE-010)."""
    with tempfile.TemporaryDirectory(prefix="pactline-parquet-") as tmp:
        out = (Path(tmp) / "batch.parquet").as_posix().replace("'", "''")
        con.execute(f"COPY ({select_sql}) TO '{out}' (FORMAT parquet, COMPRESSION zstd)", params)
        return Path(out).read_bytes()
