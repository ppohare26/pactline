"""UI end-to-end fixtures (T-UI-001…006): a seeded store and warehouse, the real API and the real
Streamlit app as subprocesses, driven by Playwright (Chromium, headless). Run: `make test-ui`."""

from __future__ import annotations

import os
import socket
import subprocess  # nosec B404 - starts this project's own servers
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import httpx
import pytest
import yaml

from pactline.config import Settings
from pactline.sources import faults
from pactline.store import db
from pactline.store.db import session
from pactline.store.lineage import Edge, replace_edges
from tests.pipeline_helpers import ROOT, make_pipeline, write_synthetic_cmapss
from tests.unit.api.conftest import KEY

START = date(2026, 1, 1)
DAYS = 10  # simulated period; 4 clean days are loaded, the Chaos Lab reloads one
LOADED = 4


@dataclass
class Stack:
    ui: str
    api: str
    settings: Settings


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait(url: str, proc: subprocess.Popen[bytes], timeout: float = 90) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"{url}: server exited with {proc.returncode}")
        try:
            if httpx.get(url, timeout=2).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    raise RuntimeError(f"{url} did not come up")


def _seed(root: Path, cmapss: Path, env: dict[str, str]) -> Settings:
    child = {k: v for k, v in os.environ.items() if not k.startswith("PACTLINE_")} | env
    # Every contract, then a second version of one, for the comparison journey (the real CLI).
    v2 = yaml.safe_load((ROOT / "contracts" / "work_orders.odcs.yaml").read_text())
    v2["version"] = "2.1.0"
    v2.setdefault("tags", []).append("ui-test")
    draft = root / "drafts" / "work_orders.odcs.yaml"
    draft.parent.mkdir()
    draft.write_text(yaml.safe_dump(v2, sort_keys=False))
    for args in (["contracts", "publish"], ["contracts", "publish", str(draft)]):
        subprocess.run(  # nosec B603
            [sys.executable, "-m", "pactline", *args], cwd=ROOT, env=child, check=True, capture_output=True
        )
    settings = Settings(_env_file=None, metadata_url=env["PACTLINE_METADATA_URL"], api_key=KEY)  # type: ignore[call-arg,arg-type]
    with session(settings) as s:
        replace_edges(s, [Edge("landing/engine_telemetry", "bronze/engine_telemetry", "dagster"),
                          Edge("bronze/engine_telemetry", "silver/engine_telemetry", "dagster"),
                          Edge("silver/engine_telemetry", "gold/fct_flight_cycle", "dbt")])  # fmt: skip
    # Clean days, plus a fault that quarantines rows and opens an incident (day 3, 10:00).
    unit_switch = faults.parse("dq06-unit-switch@2026-01-03T10", START)
    pipe = make_pipeline(root, cmapss, days=DAYS, faults=[unit_switch], api_key=KEY,
                         metadata_url=env["PACTLINE_METADATA_URL"])  # fmt: skip
    pipe.run_days(START, LOADED)
    db.dispose_all()
    return pipe.settings


@pytest.fixture(scope="session")
def stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Stack]:
    root = tmp_path_factory.mktemp("ui-stack")
    cmapss = write_synthetic_cmapss(tmp_path_factory.mktemp("ui-cmapss"))
    api_port, ui_port = _port(), _port()
    env = {
        "PACTLINE_METADATA_URL": f"sqlite:///{root / 'metadata.sqlite'}",
        "PACTLINE_WAREHOUSE_PATH": str(root / "warehouse" / "pactline.duckdb"),
        "PACTLINE_LANDING_URL": str(root / "landing"),
        "PACTLINE_CMAPSS_DIR": str(cmapss),
        "PACTLINE_CONTRACTS_DIR": str(ROOT / "contracts"),
        "PACTLINE_DBT_PROJECT_DIR": str(ROOT / "transform"),
        "PACTLINE_SIM_DAYS": str(DAYS),
        "PACTLINE_API_KEY": KEY,
        "PACTLINE_API_PORT": str(api_port),
        "PACTLINE_API_URL": f"http://127.0.0.1:{api_port}",
        "PACTLINE_UI_URL": f"http://127.0.0.1:{ui_port}",
        "PACTLINE_LOG_LEVEL": "WARNING",
    }
    settings = _seed(root, cmapss, env)
    child_env = {k: v for k, v in os.environ.items() if not k.startswith("PACTLINE_")} | env
    logs = root / "logs"
    logs.mkdir()
    api = subprocess.Popen(  # nosec B603
        [sys.executable, "-m", "pactline", "serve"], cwd=root, env=child_env,
        stdout=(logs / "api.log").open("wb"), stderr=subprocess.STDOUT,
    )  # fmt: skip
    ui = subprocess.Popen(  # nosec B603
        [sys.executable, "-m", "streamlit", "run", str(ROOT / "app" / "streamlit_app.py"),
         "--server.port", str(ui_port), "--server.address", "127.0.0.1", "--server.headless", "true",
         "--browser.gatherUsageStats", "false"],
        cwd=root, env=child_env, stdout=(logs / "ui.log").open("wb"), stderr=subprocess.STDOUT,
    )  # fmt: skip
    try:
        _wait(f"http://127.0.0.1:{api_port}/api/v1/ready", api)
        _wait(f"http://127.0.0.1:{ui_port}/_stcore/health", ui)
        yield Stack(f"http://127.0.0.1:{ui_port}", f"http://127.0.0.1:{api_port}", settings)
    finally:
        for proc in (ui, api):
            proc.terminate()
            proc.wait(15)
        for name in ("api.log", "ui.log"):
            sys.stderr.write(
                f"\n---- {name} (tail) ----\n" + (logs / name).read_text(errors="replace")[-3000:]
            )
