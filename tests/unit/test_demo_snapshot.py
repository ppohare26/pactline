"""The hosted demo's snapshot and runtime (ADR-0015, T-API-005, FR-23)."""

from __future__ import annotations

import io
import json
import shutil
import sqlite3
import tarfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pytest
from typer.testing import CliRunner

from pactline.cli import app
from pactline.config import Environment, Settings
from pactline.contracts.models import Severity
from pactline.demo import hosted, snapshot
from pactline.engine.runner import RuleResult, RunCounts, RunResult
from pactline.store.runs import record_run

BUILT = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)


@pytest.fixture
def workspace(tmp_path: Path, repo_root: Path) -> Path:
    """A demo workspace: the test's (migrated, empty) metadata store, a warehouse and contracts."""
    (tmp_path / "warehouse").mkdir()
    with duckdb.connect(str(tmp_path / snapshot.WAREHOUSE)) as con:
        con.execute("CREATE TABLE t AS SELECT 1 AS v")
    shutil.copytree(repo_root / "contracts", tmp_path / "contracts")
    return tmp_path


def _pin(tmp_path: Path, tarball: Path, sha: str | None = None) -> Path:
    pin = tmp_path / "pin.json"
    doc = {
        "url": "https://example.invalid/s.tar.gz",
        "sha256": sha or snapshot.sha256_of(tarball),
        "built_at": "x",
    }
    pin.write_text(json.dumps(doc))
    return pin


def test_build_packs_the_expected_files_with_a_manifest(workspace: Path, tmp_path: Path) -> None:
    tarball, manifest = snapshot.build(workspace, tmp_path / "out", source="test", now=BUILT)
    with tarfile.open(tarball) as tar:
        names = tar.getnames()
        assert all(m.uid == 0 and m.uname == "" for m in tar.getmembers())  # no build-machine user
    assert {snapshot.METADATA, snapshot.WAREHOUSE, snapshot.MANIFEST} <= set(names)
    assert any(n.startswith("contracts/") and n.endswith(".odcs.yaml") for n in names)
    assert manifest["built_at"] == "2026-12-22T10:00:00Z" and manifest["summaries"] == "template"
    assert set(manifest["files"]) == set(names) - {snapshot.MANIFEST}


def test_build_is_reproducible(workspace: Path, tmp_path: Path) -> None:
    a, _ = snapshot.build(workspace, tmp_path / "a", source="test", now=BUILT)
    b, _ = snapshot.build(workspace, tmp_path / "b", source="test", now=BUILT)
    with tarfile.open(a) as ta, tarfile.open(b) as tb:
        assert [(m.name, m.mtime, m.mode) for m in ta] == [(m.name, m.mtime, m.mode) for m in tb]


@pytest.mark.parametrize("missing", [snapshot.METADATA, snapshot.WAREHOUSE])
def test_build_needs_the_stores(workspace: Path, tmp_path: Path, missing: str) -> None:
    (workspace / missing).unlink()
    with pytest.raises(snapshot.SnapshotError, match="missing"):
        snapshot.build(workspace, tmp_path / "out", source="test")


def test_build_needs_contracts(workspace: Path, tmp_path: Path) -> None:
    shutil.rmtree(workspace / "contracts")
    (workspace / "contracts").mkdir()
    with pytest.raises(snapshot.SnapshotError, match="no contracts"):
        snapshot.build(workspace, tmp_path / "out", source="test")


def test_audit_refuses_a_local_path(workspace: Path, tmp_path: Path) -> None:
    contract = next((workspace / "contracts").glob("*.odcs.yaml"))
    contract.write_text(contract.read_text() + "\n# built in /Users/someone/pactline\n")
    with pytest.raises(snapshot.SnapshotError, match="local path"):
        snapshot.build(workspace, tmp_path / "out", source="test")
    with pytest.raises(snapshot.SnapshotError, match="local path"):
        snapshot.build(workspace, tmp_path / "out", source="/home/runner/work")


def test_audit_refuses_a_stored_model_summary(workspace: Path, tmp_path: Path) -> None:
    rules = [RuleResult("t.v:range", "v", "range", Severity.ERROR, 3)]
    run = RunResult(
        "r", "c", "1.0.0", "t", "B-01", "succeeded", RunCounts(10, 7, 3, 0, 0), rule_results=rules
    )
    record_run(Settings(), run, "load")
    with sqlite3.connect(workspace / snapshot.METADATA) as con:
        con.execute("UPDATE incident SET ai_summary = '{}'")
    with pytest.raises(snapshot.SnapshotError, match="model summary"):
        snapshot.build(workspace, tmp_path / "out", source="test")


def test_fetch_verifies_and_unpacks_a_local_tarball(workspace: Path, tmp_path: Path) -> None:
    tarball, built = snapshot.build(workspace, tmp_path / "out", source="test", now=BUILT)
    manifest = snapshot.fetch(snapshot.Pin.load(_pin(tmp_path, tarball)), tmp_path / "cache", local=tarball)
    assert manifest == built
    assert (tmp_path / "cache" / "snapshot" / snapshot.WAREHOUSE).is_file()


def test_fetch_refuses_a_tarball_that_is_not_pinned(workspace: Path, tmp_path: Path) -> None:
    tarball, _ = snapshot.build(workspace, tmp_path / "out", source="test")
    pin = snapshot.Pin.load(_pin(tmp_path, tarball, sha="0" * 64))
    with pytest.raises(snapshot.SnapshotError, match="refusing"):
        snapshot.fetch(pin, tmp_path / "cache", local=tarball)
    assert not (tmp_path / "cache" / "snapshot").exists()  # nothing unpacked


@contextmanager
def _served(body: bytes) -> Iterator[None]:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.scheme == "https"
        return httpx.Response(200, content=body)

    real = httpx.stream

    def stream(method: str, url: str, **kw: Any) -> Any:
        kw.pop("follow_redirects", None)
        client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
        return client.stream(method, url, **kw)

    httpx.stream = stream  # type: ignore[assignment]
    try:
        yield
    finally:
        httpx.stream = real


def test_fetch_downloads_the_pinned_asset(workspace: Path, tmp_path: Path) -> None:
    tarball, _ = snapshot.build(workspace, tmp_path / "out", source="test")
    with _served(tarball.read_bytes()):
        manifest = snapshot.fetch(snapshot.Pin.load(_pin(tmp_path, tarball)), tmp_path / "cache")
    assert manifest["source"] == "test"


def test_fetch_refuses_an_oversized_download(
    workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tarball, _ = snapshot.build(workspace, tmp_path / "out", source="test")
    monkeypatch.setattr(snapshot, "MAX_BYTES", 10)
    with _served(tarball.read_bytes()), pytest.raises(snapshot.SnapshotError, match="larger"):
        snapshot.fetch(snapshot.Pin.load(_pin(tmp_path, tarball)), tmp_path / "cache")


def _tar(path: Path, members: dict[str, bytes], link: tuple[str, str] | None = None) -> Path:
    with tarfile.open(path, "w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        if link:
            info = tarfile.TarInfo(link[0])
            info.type, info.linkname = tarfile.SYMTYPE, link[1]
            tar.addfile(info)
    return path


def test_extract_refuses_a_link_out_of_the_folder(tmp_path: Path) -> None:
    bad = _tar(tmp_path / "bad.tar.gz", {snapshot.MANIFEST: b'{"files": {}}'}, link=("evil", "/etc/passwd"))
    with pytest.raises(tarfile.TarError):
        snapshot.extract(bad, tmp_path / "x")


def test_extract_refuses_unexpected_or_changed_files(tmp_path: Path) -> None:
    extra = _tar(tmp_path / "extra.tar.gz", {snapshot.MANIFEST: b'{"files": {}}', "extra.txt": b"x"})
    with pytest.raises(snapshot.SnapshotError, match="unexpected"):
        snapshot.extract(extra, tmp_path / "a")
    changed = _tar(tmp_path / "changed.tar.gz",
                   {snapshot.MANIFEST: json.dumps({"files": {"f": "0" * 64}}).encode(), "f": b"x"})  # fmt: skip
    with pytest.raises(snapshot.SnapshotError, match="does not match"):
        snapshot.extract(changed, tmp_path / "b")
    bare = _tar(tmp_path / "bare.tar.gz", {"f": b"x"})
    with pytest.raises(snapshot.SnapshotError, match="no manifest"):
        snapshot.extract(bare, tmp_path / "c")


@pytest.mark.parametrize(
    ("doc", "match"),
    [
        ({"url": "https://x", "sha256": "abc", "built_at": "x"}, "SHA-256"),
        ({"url": "http://x", "sha256": "a" * 64, "built_at": "x"}, "https"),
    ],
)
def test_pin_is_checked(tmp_path: Path, doc: dict[str, str], match: str) -> None:
    (tmp_path / "p.json").write_text(json.dumps(doc))
    with pytest.raises(snapshot.SnapshotError, match=match):
        snapshot.Pin.load(tmp_path / "p.json")


def test_the_committed_pin_is_valid(repo_root: Path) -> None:
    pin = snapshot.Pin.load(repo_root / "app" / "demo_snapshot.json")
    assert pin.url.startswith("https://github.com/ppohare26/pactline/releases/download/demo-snapshot/")


def test_hosted_demo_reads_through_the_in_process_api(workspace: Path, tmp_path: Path) -> None:
    tarball, _ = snapshot.build(workspace, tmp_path / "out", source="test", now=BUILT)
    demo = hosted.prepare(_pin(tmp_path, tarball), tmp_path / "cache", local=tarball)
    s = demo.settings
    assert s.env is Environment.DEMO and s.api_key is None and not s.chaos_allowed and not s.ai_enabled
    assert "Demo snapshot built on 2026-12-22 10:00:00 UTC" in demo.notice
    api = hosted.in_process_client(s)
    assert not api.can_write
    assert api.get("/health")["status"] == "ok"
    assert api.items("/incidents") == []
    assert api.get("/chaos/scenarios")["enabled"] is False


def test_cli_builds_and_verifies_a_snapshot(workspace: Path, tmp_path: Path) -> None:
    runner = CliRunner()
    pin = tmp_path / "pin.json"
    r = runner.invoke(app, ["demo", "snapshot", "--workspace", str(workspace), "--out", str(tmp_path / "o"),
                            "--source", "ci", "--pin", str(pin)])  # fmt: skip
    assert r.exit_code == 0, r.output
    out = json.loads(r.output)
    assert json.loads(pin.read_text())["sha256"] == out["sha256"]
    tarball = Path(out["path"])
    ok = runner.invoke(app, ["demo", "verify", "--pin", str(pin), "--tarball", str(tarball),
                             "--dest", str(tmp_path / "d")])  # fmt: skip
    assert ok.exit_code == 0 and "files verified" in ok.output
    pin.write_text(json.dumps({**json.loads(pin.read_text()), "sha256": "0" * 64}))
    bad = runner.invoke(app, ["demo", "verify", "--pin", str(pin), "--tarball", str(tarball),
                              "--dest", str(tmp_path / "e")])  # fmt: skip
    assert bad.exit_code == 1


def test_cli_snapshot_reports_a_bad_workspace(tmp_path: Path) -> None:
    r = CliRunner().invoke(
        app, ["demo", "snapshot", "--workspace", str(tmp_path / "none"), "--out", str(tmp_path)]
    )
    assert r.exit_code == 2


def test_demo_requirements_are_light_and_match_the_lock(repo_root: Path) -> None:
    """app/requirements.txt (Community Cloud) pins only what the API and UI need, at uv.lock's versions."""
    import tomllib

    locked = {p["name"]: p["version"] for p in tomllib.loads((repo_root / "uv.lock").read_text())["package"]}
    lines = [
        ln for ln in (repo_root / "app" / "requirements.txt").read_text().splitlines() if ln and ln[0] != "#"
    ]
    pins = dict(ln.split("==") for ln in lines)
    assert {"streamlit", "fastapi", "duckdb", "sqlalchemy"} <= set(pins)
    assert not {n for n in pins if n.startswith(("dagster", "dbt", "scikit", "psycopg"))}
    assert {n: v for n, v in pins.items() if locked.get(n) != v} == {}


def test_each_build_is_a_new_asset_and_the_pin_points_at_it(workspace: Path, tmp_path: Path) -> None:
    """D-052: a rebuild must not replace the asset the live demo is pinned to."""
    a, _ = snapshot.build(workspace, tmp_path / "o", source="t", now=BUILT)
    b, _ = snapshot.build(
        workspace, tmp_path / "o", source="t", now=datetime(2026, 12, 23, 9, 30, tzinfo=UTC)
    )
    assert a.name == "pactline-demo-snapshot-20261222T100000Z.tar.gz" and a.exists() and b.exists() and a != b
    pin = tmp_path / "pin.json"
    r = CliRunner().invoke(app, ["demo", "snapshot", "--workspace", str(workspace), "--out", str(tmp_path / "c"),
                                 "--pin", str(pin)])  # fmt: skip
    assert r.exit_code == 0, r.output
    doc = json.loads(pin.read_text())
    assert (
        doc["url"]
        == "https://github.com/ppohare26/pactline/releases/download/demo-snapshot/"
        + Path(json.loads(r.output)["path"]).name
    )


def test_version_comes_from_pyproject_when_not_installed(
    monkeypatch: pytest.MonkeyPatch, repo_root: Path
) -> None:
    """D-053: Community Cloud runs the source tree without installing it."""
    import importlib
    import importlib.metadata as md
    import tomllib

    import pactline

    def missing(name: str) -> str:
        raise md.PackageNotFoundError(name)

    monkeypatch.setattr(md, "version", missing)
    try:
        expected = tomllib.loads((repo_root / "pyproject.toml").read_text())["project"]["version"]
        assert importlib.reload(pactline).__version__ == expected != "0.0.0+unknown"
    finally:
        monkeypatch.undo()
        importlib.reload(pactline)
