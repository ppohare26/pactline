"""T-PIPE-006 / DQ-12: the process is killed in the middle of a write.

A child process loads partitions and is SIGKILLed while a warehouse transaction is open: after
the silver insert but before the quarantine insert, or after bronze's delete but before its
insert. The parent then checks that no partial partition is visible and that a rerun gives
exactly the result of a run that never crashed.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
from datetime import date, datetime
from pathlib import Path

import duckdb
import pytest

from pactline.pipelines.core import layer_fingerprints
from pactline.pipelines.specs import REGISTRY, TELEMETRY
from tests.pipeline_helpers import ROOT, make_pipeline

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="uses SIGKILL")

HOUR = datetime(2026, 1, 1, 7)

CHILD = textwrap.dedent(
    """
    import os, re, signal, sys
    from datetime import date, datetime
    from pathlib import Path
    from pactline.pipelines.core import Pipeline
    from pactline.pipelines.specs import REGISTRY, TELEMETRY
    from tests.pipeline_helpers import make_pipeline

    root, cmapss, pattern, preload = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4] == "1"
    pipe = make_pipeline(root, cmapss)
    pipe.run_partition(REGISTRY, date(2026, 1, 1))
    if preload:
        pipe.run_partition(TELEMETRY, datetime(2026, 1, 1, 7))

    class KillOn:
        # Forwards to the real connection; SIGKILLs the process instead of running the statement
        # that matches `pattern`, i.e. while the surrounding transaction is still open.
        def __init__(self, con):
            self._con, self._armed = con, True
        def execute(self, sql, *args, **kwargs):
            if self._armed and re.search(pattern, sql):
                os.kill(os.getpid(), signal.SIGKILL)
            return self._con.execute(sql, *args, **kwargs)
        def __getattr__(self, name):
            return getattr(self._con, name)

    real_connect = Pipeline.connect
    import contextlib
    @contextlib.contextmanager
    def connect(self):
        with real_connect(self) as con:
            yield KillOn(con)
    Pipeline.connect = connect
    pipe.run_partition(TELEMETRY, datetime(2026, 1, 1, 7))
    print("NOT KILLED")
    """
)


def _crash(root: Path, cmapss: Path, pattern: str, preload: bool) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    return subprocess.run(
        [sys.executable, "-c", CHILD, str(root), str(cmapss), pattern, "1" if preload else "0"],
        capture_output=True,
        text=True,
        env=env,
        timeout=300,
        check=False,
    )


@pytest.fixture(scope="module")
def clean_prints(tmp_path_factory: pytest.TempPathFactory, cmapss_dir: Path) -> dict[str, str]:
    pipe = make_pipeline(tmp_path_factory.mktemp("clean"), cmapss_dir)
    pipe.run_partition(REGISTRY, date(2026, 1, 1))
    pipe.run_partition(TELEMETRY, HOUR)
    with pipe.connect() as con:
        return layer_fingerprints(con, ("bronze", "silver", "quarantine"))


def _rows(root: Path, sql: str) -> int:
    con = duckdb.connect(str(root / "warehouse" / "pactline.duckdb"))
    try:
        row = con.execute(sql).fetchone()
        return int(row[0]) if row else 0
    finally:
        con.close()


def _assert_rerun_matches(root: Path, cmapss: Path, clean: dict[str, str]) -> None:
    pipe = make_pipeline(root, cmapss)
    pipe.run_partition(TELEMETRY, HOUR)
    with pipe.connect() as con:
        assert layer_fingerprints(con, ("bronze", "silver", "quarantine")) == clean


@pytest.mark.parametrize("preload", [False, True], ids=["first-load", "rerun"])
def test_kill_inside_the_routing_transaction(
    tmp_path: Path, cmapss_dir: Path, clean_prints: dict[str, str], preload: bool
) -> None:
    proc = _crash(tmp_path, cmapss_dir, r'^INSERT INTO "quarantine"\."engine_telemetry"', preload)
    assert proc.returncode == -signal.SIGKILL, proc.stdout + proc.stderr
    batch = TELEMETRY.batch_id(HOUR)
    silver = _rows(tmp_path, f"SELECT count(*) FROM silver.engine_telemetry WHERE _batch_id = '{batch}'")
    if preload:
        # The earlier complete load is still there, untouched: the half-done replacement vanished.
        assert silver == int(clean_prints["silver.engine_telemetry"].split(":")[0])
    else:
        assert silver == 0  # the silver insert ran but was never committed
    _assert_rerun_matches(tmp_path, cmapss_dir, clean_prints)


def test_kill_inside_the_bronze_transaction(
    tmp_path: Path, cmapss_dir: Path, clean_prints: dict[str, str]
) -> None:
    proc = _crash(tmp_path, cmapss_dir, r'^INSERT INTO "bronze"\."engine_telemetry"', True)
    assert proc.returncode == -signal.SIGKILL, proc.stdout + proc.stderr
    batch = TELEMETRY.batch_id(HOUR)
    # bronze's DELETE of the previous load ran but was not committed: the previous load survives.
    expected = int(clean_prints["bronze.engine_telemetry"].split(":")[0])
    assert (
        _rows(tmp_path, f"SELECT count(*) FROM bronze.engine_telemetry WHERE _batch_id = '{batch}'")
        == expected
    )
    _assert_rerun_matches(tmp_path, cmapss_dir, clean_prints)
