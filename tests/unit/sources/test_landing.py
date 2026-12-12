"""Landing zone through fsspec (ADR-0005): atomic writes, safe paths, any filesystem."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from pactline.sources.landing import Landing


@pytest.fixture(params=["local", "memory"])
def landing(request: pytest.FixtureRequest, tmp_path: Path) -> Landing:
    if request.param == "local":
        return Landing(str(tmp_path / "landing"))
    return Landing(f"memory://landing-{uuid.uuid4().hex}")


def test_write_read_and_list(landing: Landing) -> None:
    landing.write_bytes("a/2026-01-01/x.parquet", b"one")
    landing.write_bytes("a/2026-01-01/y.parquet", b"two")
    assert landing.exists("a/2026-01-01/x.parquet")
    assert landing.read_bytes("a/2026-01-01/y.parquet") == b"two"
    assert landing.files("a/2026-01-01") == ["a/2026-01-01/x.parquet", "a/2026-01-01/y.parquet"]
    assert landing.files("missing") == []


def test_writes_leave_no_temporary_files(landing: Landing) -> None:
    landing.write_bytes("b/f.json", b"{}")
    landing.write_bytes("b/f.json", b"{} ")  # overwrite in place
    assert landing.files("b") == ["b/f.json"]
    assert landing.read_bytes("b/f.json") == b"{} "


@pytest.mark.parametrize("bad", ["/etc/passwd", "../outside", "a/../../b"])
def test_paths_stay_inside_the_root(landing: Landing, bad: str) -> None:
    with pytest.raises(ValueError, match="relative"):
        landing.path(bad)


def test_local_copies_for_remote_filesystems(landing: Landing) -> None:
    landing.write_bytes("c/d.bin", b"payload")
    with landing.local_copies(["c/d.bin"]) as paths:
        assert Path(paths[0]).read_bytes() == b"payload"
    assert landing.is_local == (not landing.url.startswith("memory://"))
