"""Chaos mode (FR-24): T-CHAOS-001, every scenario injected through the API and detected as the
test plan §3 says, on a warehouse that already holds six clean days (the Chaos Lab's situation)."""

from __future__ import annotations

import shutil
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pactline.api.app import create_app
from pactline.config import Settings
from pactline.pipelines.chaos import ChaosLab
from pactline.pipelines.core import Pipeline
from pactline.sources.faults import SCENARIOS, Fault
from pactline.store import db
from tests.pipeline_helpers import make_pipeline, make_settings, store_rows
from tests.unit.api.conftest import KEY, WRITE

V1 = "/api/v1"
START = date(2026, 1, 1)
DAYS = 8
LOADED = 6  # clean days loaded before any chaos job

# Where each scenario is injected (inside the loaded days, so history exists) and what must show.
Check = Callable[[dict[str, Any], Settings], bool]


def _quarantined_by(rule: str) -> Check:
    def check(job: dict[str, Any], s: Settings) -> bool:
        rows = store_rows(s, "SELECT count(*) FROM incident WHERE rule_key LIKE :r", {"r": f"%{rule}%"})
        return job["rows_quarantined"] > 0 and rows[0][0] > 0

    return check


def _blocked(job: dict[str, Any], s: Settings) -> bool:
    return bool(job["blocked"]) and set(job["blocked"]) <= set(job["affected"])


def _not_delivered(job: dict[str, Any], s: Settings) -> bool:
    """DQ-09 on a day already loaded: the earlier load's rows stay, so freshness holds; every
    hour of the outage is recorded as not delivered and its volume check opens an incident.
    (On a first load freshness is breached too: tests/pipeline/test_faults.py.)"""
    marks = ",".join(f"'{b}'" for b in job["affected"])
    statuses = store_rows(s, f"SELECT DISTINCT status FROM pipeline_run WHERE partition_key IN ({marks}) "
                             "AND orchestrator_run_id = :r", {"r": job["run_id"]})  # fmt: skip
    return statuses == [("no_delivery",)] and bool(job["incident_ids"])


def _drift(job: dict[str, Any], s: Settings) -> bool:  # DQ-04: rows load, no incident
    return job["rows_quarantined"] == 0 and not job["blocked"] and not job["incident_ids"]


def _deduplicated(job: dict[str, Any], s: Settings) -> bool:  # DQ-08
    rows = store_rows(s, "SELECT sum(rows_deduplicated) FROM pipeline_run WHERE partition_key = :b",
                      {"b": job["affected"][0]})  # fmt: skip
    return job["rows_quarantined"] == 0 and (rows[0][0] or 0) > 0


CASES: dict[str, tuple[str, Check]] = {
    "dq04-new-column": ("2026-01-04T01", _drift),
    "dq05-missing-column": ("2026-01-04T03", _blocked),
    "dq06-unit-switch": ("2026-01-04T10", _quarantined_by("t50")),
    "dq07-stuck-sensor": ("2026-01-01T00", _quarantined_by("tel_stuck_sensor")),
    "dq08-duplicate-batch": ("2026-01-04T12", _deduplicated),
    "dq09-outage": ("2026-01-04T12", _not_delivered),
    "dq10-volume-drop": ("2026-01-04T07", lambda job, s: bool(job["incident_ids"])),
    "dq11-missing-engine": ("2026-01-04", _quarantined_by("")),
    "dq16-cycle-reset": ("2026-01-04T04", _quarantined_by("tel_cycle_monotonic")),
    "dq17-late-beyond-window": ("2026-01-04T08", _quarantined_by("tel_late_arrival")),
    "dq18-t50-spike": ("2026-01-06T14", _quarantined_by("tel_t50_spike")),
    "dq19-type-change": ("2026-01-04T05", _blocked),
    "cmms-new-type": ("2026-01-04", _quarantined_by("")),
}


@dataclass
class Base:
    root: Path
    cmapss: Path


@pytest.fixture(scope="module")
def base(tmp_path_factory: pytest.TempPathFactory, cmapss_dir: Path) -> Base:
    root = tmp_path_factory.mktemp("chaos-base")
    make_pipeline(root, cmapss_dir, days=DAYS).run_days(START, LOADED)
    db.dispose_all()
    return Base(root, cmapss_dir)


@pytest.fixture
def lab(base: Base, tmp_path: Path) -> Iterator[tuple[TestClient, Settings]]:
    for part in ("warehouse", "landing"):
        shutil.copytree(base.root / part, tmp_path / part)
    shutil.copyfile(base.root / "metadata.sqlite", tmp_path / "metadata.sqlite")
    settings = make_settings(tmp_path, base.cmapss, DAYS, api_key=KEY)

    def factory(s: Settings, faults: list[Fault]) -> Pipeline:
        return make_pipeline(tmp_path, base.cmapss, days=DAYS, faults=faults, api_key=KEY)

    app = create_app(settings)
    app.state.chaos = ChaosLab(settings, factory)
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, settings
    app.state.chaos.join()
    db.dispose_all()


def _wait(client: TestClient, job_id: str, timeout: float = 120) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job: dict[str, Any] = client.get(f"{V1}/chaos/jobs/{job_id}").json()
        if job["status"] in ("succeeded", "failed"):
            return job
        time.sleep(0.2)
    raise AssertionError(f"chaos job {job_id} did not finish")


def test_every_scenario_has_a_case() -> None:
    assert set(CASES) == set(SCENARIOS)


@pytest.mark.parametrize("scenario", sorted(CASES))
def test_every_scenario_is_injected_and_detected(lab: tuple[TestClient, Settings], scenario: str) -> None:
    """T-CHAOS-001 (API path; the CLI path is tests/pipeline/test_faults.py)."""
    client, settings = lab
    start, detected = CASES[scenario]
    r = client.post(f"{V1}/chaos/{scenario}", json={"start": start}, headers=WRITE)
    assert r.status_code == 202, r.text
    job = _wait(client, r.json()["id"])
    assert job["status"] == "succeeded", job["error"]
    assert job["affected"], "the fault window touched no batch"
    assert detected(job, settings), job


def test_a_chaos_job_opens_incidents_and_alerts(lab: tuple[TestClient, Settings]) -> None:
    client, _ = lab
    job = _wait(client, client.post(f"{V1}/chaos/dq06-unit-switch", json={"start": "2026-01-04T10"},
                                    headers=WRITE).json()["id"])  # fmt: skip
    assert job["incident_ids"]
    detail = client.get(f"{V1}/incidents/{job['incident_ids'][0]}").json()
    assert detail["alerts"] and detail["alerts"][0]["status"] == "logged"
    assert client.get(f"{V1}/alerts").json()["items"]
    # Repeating the job reloads the same partitions: the incident recurs, its alert is suppressed.
    again = _wait(client, client.post(f"{V1}/chaos/dq06-unit-switch", json={"start": "2026-01-04T10"},
                                      headers=WRITE).json()["id"])  # fmt: skip
    assert again["status"] == "succeeded"
    statuses = [a["status"] for a in client.get(f"{V1}/incidents/{job['incident_ids'][0]}").json()["alerts"]]
    assert statuses[0] == "logged" and "suppressed" in statuses[1:]
