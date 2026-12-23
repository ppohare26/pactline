"""Chaos routes (FR-24): access rules, errors and job state, with a stand-in pipeline. The real
pipeline under every scenario is tests/pipeline/test_chaos.py (T-CHAOS-001)."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pactline.api.app import create_app
from pactline.config import Environment, Settings
from pactline.pipelines import chaos
from pactline.pipelines.chaos import ChaosError, ChaosLab
from pactline.pipelines.core import DayResult
from pactline.sources.faults import SCENARIOS, Fault, parse
from tests.unit.api.conftest import KEY, WRITE

V1 = "/api/v1"


class FakePipe:
    def __init__(self, faults: list[Fault], gate: threading.Event | None, fail: bool) -> None:
        self.faults, self.gate, self.fail = faults, gate, fail
        self.days: list[date] = []

    def ensure_tables(self) -> None:
        pass

    def run_day(self, day: date, run_id: str) -> DayResult:
        if self.gate is not None:
            self.gate.wait(10)
        if self.fail:
            raise RuntimeError("warehouse exploded")
        self.days.append(day)
        return DayResult(day)


@pytest.fixture
def gate() -> threading.Event:
    return threading.Event()


def _client(settings: Settings, gate: threading.Event | None = None, fail: bool = False) -> TestClient:
    app = create_app(settings)
    app.state.chaos = ChaosLab(settings, lambda s, faults: FakePipe(faults, gate, fail))  # type: ignore[arg-type,return-value]
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with _client(settings) as c:
        yield c


def _wait(c: TestClient, job_id: str) -> dict[str, Any]:
    for _ in range(200):
        job: dict[str, Any] = c.get(f"{V1}/chaos/jobs/{job_id}").json()
        if job["status"] in ("succeeded", "failed"):
            return job
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def test_scenarios_lists_injectable_and_covered(client: TestClient) -> None:
    body = client.get(f"{V1}/chaos/scenarios").json()
    assert body["enabled"] is True and body["default_start"] == "2026-01-06"
    assert {s["id"] for s in body["scenarios"]} == set(SCENARIOS)
    windows = {s["id"]: s["window"] for s in body["scenarios"]}
    assert windows["dq07-stuck-sensor"] == "144 hours" and windows["dq11-missing-engine"] == "1 day"
    assert {c["dq"] for c in body["covered_by_tests"]} >= {"DQ-12", "DQ-13", "DQ-14", "DQ-15"}
    dqs = {s["dq"] for s in body["scenarios"]} | {c["dq"] for c in body["covered_by_tests"]}
    assert {f"DQ-{n:02d}" for n in range(4, 20)} <= dqs  # FR-24: DQ-04 to DQ-19, all accounted for


def test_start_and_follow_a_job(client: TestClient) -> None:
    r = client.post(f"{V1}/chaos/dq06-unit-switch", json={"start": "2026-01-03T10"}, headers=WRITE)
    assert r.status_code == 202
    job = _wait(client, r.json()["id"])
    assert (job["status"], job["dq"], job["days"], job["start"]) == (
        "succeeded", "DQ-06", ["2026-01-03"], "2026-01-03T10:00:00",
    )  # fmt: skip
    assert [j["id"] for j in client.get(f"{V1}/chaos/jobs").json()] == [job["id"]]


def test_default_start_and_multi_day_windows(client: TestClient) -> None:
    job = _wait(client, client.post(f"{V1}/chaos/dq07-stuck-sensor", headers=WRITE).json()["id"])
    assert job["start"] == "2026-01-06T10:00:00"
    assert job["days"] == [f"2026-01-{d:02d}" for d in range(6, 13)]  # 144 hours from 10:00


def test_write_key_is_required(client: TestClient) -> None:
    assert client.post(f"{V1}/chaos/dq06-unit-switch").status_code == 401
    assert client.post(f"{V1}/chaos/dq06-unit-switch", headers={"X-API-Key": "nope"}).status_code == 403


@pytest.mark.parametrize(
    ("settings_kw", "status"),
    [({"env": Environment.DEMO}, 404), ({"chaos_enabled": False}, 403)],  # demo: not mounted (T-API-005)
)
def test_disabled_in_demo_mode_or_by_setting(
    settings: Settings, settings_kw: dict[str, Any], status: int
) -> None:
    off = settings.model_copy(update=settings_kw)
    with _client(off) as c:
        r = c.post(f"{V1}/chaos/dq06-unit-switch", headers=WRITE)
        assert r.status_code == status
        if status == 403:
            assert r.json()["error"]["code"] == "chaos_disabled"
        assert c.get(f"{V1}/chaos/scenarios").json()["enabled"] is False


@pytest.mark.parametrize(
    ("path", "body", "status", "code"),
    [
        ("dq99-nope", None, 404, "unknown_scenario"),
        ("dq06-unit-switch", {"start": "tomorrow"}, 422, "validation_error"),
        ("dq06-unit-switch", {"start": "2026-13-01"}, 422, "bad_start"),
        ("dq06-unit-switch", {"start": "2025-12-31T10"}, 422, "bad_start"),  # before the simulation
        ("dq07-stuck-sensor", {"start": "2026-03-01T10"}, 422, "bad_start"),  # window runs past the end
        ("dq06-unit-switch", {"start": "2026-01-02", "extra": 1}, 422, "validation_error"),
        ("DQ06; drop", None, 422, "validation_error"),
    ],
)
def test_bad_requests(client: TestClient, path: str, body: Any, status: int, code: str) -> None:
    r = client.post(f"{V1}/chaos/{path}", json=body, headers=WRITE)
    assert r.status_code == status and r.json()["error"]["code"] == code, r.text


def test_one_job_at_a_time(settings: Settings, gate: threading.Event) -> None:
    with _client(settings, gate) as c:
        first = c.post(f"{V1}/chaos/dq06-unit-switch", headers=WRITE)
        assert first.status_code == 202
        busy = c.post(f"{V1}/chaos/dq05-missing-column", headers=WRITE)
        assert busy.status_code == 409 and busy.json()["error"]["code"] == "busy"
        gate.set()
        assert _wait(c, first.json()["id"])["status"] == "succeeded"
        assert c.post(f"{V1}/chaos/dq05-missing-column", headers=WRITE).status_code == 202


def test_a_failing_job_reports_its_error(settings: Settings) -> None:
    with _client(settings, fail=True) as c:
        job = _wait(c, c.post(f"{V1}/chaos/dq06-unit-switch", headers=WRITE).json()["id"])
        assert job["status"] == "failed" and job["error"] == "RuntimeError: warehouse exploded"
        assert job["ended_at"] is not None


@pytest.mark.parametrize("fail", [True, False])
def test_a_job_looks_finished_only_once_it_has_an_end_time(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, fail: bool
) -> None:
    """D-057: the API polls jobs from another thread, so `status` must change last."""
    seen: list[tuple[str, bool]] = []

    class Spy(chaos.ChaosJob):
        def __setattr__(self, name: str, value: Any) -> None:
            super().__setattr__(name, value)
            if name in ("status", "ended_at"):
                seen.append((self.status, self.ended_at is not None))

    monkeypatch.setattr(chaos, "ChaosJob", Spy)
    lab = ChaosLab(settings, lambda s, faults: FakePipe(faults, None, fail))  # type: ignore[arg-type,return-value]
    job = lab.start("dq06-unit-switch", wait=True)
    assert job.status == ("failed" if fail else "succeeded")
    assert all(ended for status, ended in seen if status in ("succeeded", "failed"))


def test_unknown_job(client: TestClient) -> None:
    assert client.get(f"{V1}/chaos/jobs/0123456789ab").status_code == 404
    assert client.get(f"{V1}/chaos/jobs/not-a-job").status_code == 422


def test_finished_jobs_are_trimmed(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chaos, "MAX_JOBS", 2)
    lab = ChaosLab(settings, lambda s, faults: FakePipe(faults, None, False))  # type: ignore[arg-type,return-value]
    for _ in range(4):
        lab.start("dq06-unit-switch", wait=True)
    assert len(lab.jobs) <= 3  # the trim runs before each new job is added
    with pytest.raises(ChaosError):
        lab.get("missing")


def test_window_days_cover_day_and_hour_faults() -> None:
    assert chaos.window_days(parse("dq09-outage@2026-01-02T20", date(2026, 1, 1))) == [
        date(2026, 1, 2),
        date(2026, 1, 3),
    ]
    assert chaos.window_days(parse("dq11-missing-engine@2026-01-04", date(2026, 1, 1))) == [date(2026, 1, 4)]


def test_default_pipeline_is_the_real_one(settings: Settings) -> None:
    pipe = chaos.default_pipeline(settings, [parse("dq06-unit-switch", date(2026, 1, 2))])
    assert pipe.faults[0].id == "dq06-unit-switch"


def test_settings_key_fixture_is_used(settings: Settings) -> None:
    assert settings.api_key is not None and settings.api_key.get_secret_value() == KEY
