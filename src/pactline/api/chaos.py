"""Chaos routes (Stage 8, FR-24; architecture §5): list scenarios, start a job, follow it.

`POST /chaos/{scenario}` needs the API key and works only when chaos is allowed
(`PACTLINE_CHAOS_ENABLED`, never in demo mode): 403 `chaos_disabled` otherwise. One job runs at a
time (409 `busy`); the job runs in the API process, in the background, and reloads the days its
fault covers (see `pactline.pipelines.chaos`).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Request
from fastapi import Path as FastApiPath

from pactline.api import schemas as m
from pactline.api.app import ERRORS, ApiError, SettingsDep, Writer
from pactline.pipelines.chaos import COVERED_BY_TESTS, ChaosError, ChaosLab, default_start, window_label
from pactline.sources.faults import SCENARIOS

__all__ = ["ChaosLab", "chaos_routes"]

chaos_routes = APIRouter(tags=["chaos"], responses=ERRORS)
ScenarioId = Annotated[str, FastApiPath(pattern=r"^[a-z0-9-]{1,40}$")]
JobId = Annotated[str, FastApiPath(pattern=r"^[0-9a-f]{12}$")]
STATUS = {"unknown_scenario": 404, "bad_start": 422, "busy": 409, "not_found": 404}


def _lab(request: Request) -> ChaosLab:
    lab: ChaosLab = request.app.state.chaos
    return lab


@chaos_routes.get("/chaos/scenarios", response_model=m.ChaosScenarios)
def list_scenarios(settings: SettingsDep) -> m.ChaosScenarios:
    """The injectable fault scenarios, and the DQ scenarios covered by automated tests instead."""
    last = settings.sim_start + timedelta(days=settings.sim_days - 1)
    return m.ChaosScenarios(
        enabled=settings.chaos_allowed,
        default_start=default_start(settings).isoformat(),
        first_day=settings.sim_start.isoformat(),
        last_day=last.isoformat(),
        scenarios=[
            m.ChaosScenarioOut(
                id=s.id,
                dq=s.dq,
                source=s.source.name,
                window=window_label(s),
                summary=s.summary,
                expected=s.expected,
            )
            for s in SCENARIOS.values()
        ],
        covered_by_tests=[
            m.CoveredScenario(dq=dq, summary=summary, covered_by=tests)
            for dq, (summary, tests) in COVERED_BY_TESTS.items()
        ],
    )


@chaos_routes.post("/chaos/{scenario}", response_model=m.ChaosJobOut, status_code=202)
def start(
    scenario: ScenarioId, request: Request, settings: SettingsDep, _: Writer, body: m.ChaosStart | None = None
) -> Any:
    """Inject a fault scenario and reload the days it covers (local mode only). Returns the job;
    follow it with `GET /chaos/jobs/{id}`."""
    if not settings.chaos_allowed:
        raise ApiError(
            403, "chaos_disabled", "chaos mode is disabled here (demo mode or PACTLINE_CHAOS_ENABLED)"
        )
    try:
        return _lab(request).start(scenario, body.start if body else None)
    except ChaosError as exc:
        raise ApiError(STATUS[exc.code], exc.code, str(exc)) from exc


@chaos_routes.get("/chaos/jobs", response_model=list[m.ChaosJobOut])
def list_jobs(request: Request) -> Any:
    """Chaos jobs of this API process, newest first."""
    return sorted(_lab(request).jobs.values(), key=lambda j: j.created_at, reverse=True)


@chaos_routes.get("/chaos/jobs/{job_id}", response_model=m.ChaosJobOut)
def get_job(job_id: JobId, request: Request) -> Any:
    try:
        return _lab(request).get(job_id)
    except ChaosError as exc:
        raise ApiError(404, exc.code, str(exc)) from exc
