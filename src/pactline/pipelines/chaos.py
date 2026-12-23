"""Chaos mode (Stage 8, FR-24): inject a fault scenario on demand and run the pipeline over it.

A chaos job reloads the days the fault's window covers, with the fault injected, exactly as
`pactline pipeline run --fault ID@START --days N --no-gold` would; reloading a day replaces its
partitions atomically (DQ-01), so a job can be repeated. Jobs run one at a time in a background
thread; their state is kept in memory (the run records, incidents and alerts they produce are in
the metadata store as usual).

Scenarios that are not data faults are listed with the automated tests that cover them instead:
killing a process (DQ-12), API failures (DQ-13), a malicious SQL rule (DQ-15) are not safe to
inject live, and DQ-14 (replay) is the Quarantine page's Replay button.
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from pactline.config import Settings
from pactline.logs import log_context
from pactline.pipelines.core import DayResult, Pipeline
from pactline.pipelines.specs import Grain
from pactline.sources.faults import SCENARIOS, Fault, Scenario, parse

log = logging.getLogger(__name__)

DEFAULT_OFFSET_DAYS = 5  # the default start leaves 5 days of history (DQ-18 needs 20 cycles)
MAX_JOBS = 50  # finished jobs kept in memory

COVERED_BY_TESTS = {
    "DQ-01": ("Re-run the same partition twice", "T-PIPE-002"),
    "DQ-02": ("Backfill vs incremental", "T-PIPE-007"),
    "DQ-03": ("Reconciliation on every run", "T-ENG-034, T-PROP-002"),
    "DQ-12": ("Process killed mid-write", "T-PIPE-006"),
    "DQ-13": ("Transient API failure (429/503)", "T-PIPE-004"),
    "DQ-14": ("Replay after a contract fix", "Quarantine page: Replay; T-ENG-040"),
    "DQ-15": ("Custom SQL rule attempts a write", "T-SEC-003"),
}


class ChaosError(ValueError):
    """A chaos request that cannot run: unknown scenario, bad start, or another job running."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code  # unknown_scenario | bad_start | busy | not_found


@dataclass
class ChaosJob:
    id: str
    scenario: str
    dq: str
    start: str  # the fault window's first partition
    days: list[str]  # the days reloaded
    status: str = "queued"  # queued | running | succeeded | failed
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    started_at: datetime | None = None
    ended_at: datetime | None = None
    run_id: str = ""  # the engine run id of every partition in the job
    partitions: int = 0
    rows_quarantined: int = 0
    blocked: list[str] = field(default_factory=list)
    affected: list[str] = field(default_factory=list)  # batches the fault touched
    incident_ids: list[int] = field(default_factory=list)
    error: str | None = None

    @property
    def done(self) -> bool:
        return self.status in ("succeeded", "failed")


def window_label(scenario: Scenario) -> str:
    unit = "hour" if scenario.source.grain is Grain.HOURLY else "day"
    return f"{scenario.partitions} {unit}{'s' if scenario.partitions != 1 else ''}"


def default_start(settings: Settings) -> date:
    return settings.sim_start + timedelta(days=min(DEFAULT_OFFSET_DAYS, settings.sim_days - 1))


def window_days(fault: Fault) -> list[date]:
    """The days covering the fault's window (first partition to the last one)."""
    first = Pipeline.as_of(fault.start)
    last_key = fault.end - (timedelta(hours=1) if isinstance(fault.end, datetime) else timedelta(days=1))
    last = Pipeline.as_of(last_key)
    return [first + timedelta(days=n) for n in range((last - first).days + 1)]


def plan(settings: Settings, scenario: str, start: str | None) -> Fault:
    if scenario not in SCENARIOS:
        raise ChaosError(f"unknown scenario {scenario!r}", "unknown_scenario")
    try:
        fault = parse(f"{scenario}@{start}" if start else scenario, default_start(settings))
    except ValueError as exc:
        raise ChaosError(str(exc), "bad_start") from exc
    days = window_days(fault)
    last_day = settings.sim_start + timedelta(days=settings.sim_days - 1)
    if days[0] < settings.sim_start or days[-1] > last_day:
        raise ChaosError(
            f"the fault window must lie between {settings.sim_start} and {last_day} (the simulated period)",
            "bad_start",
        )
    return fault


PipelineFactory = Callable[[Settings, list[Fault]], Pipeline]


def default_pipeline(settings: Settings, faults: list[Fault]) -> Pipeline:
    return Pipeline(settings, faults=faults)


def run_pipeline(pipe: Pipeline, days: list[date], run_id: str) -> list[DayResult]:
    pipe.ensure_tables()
    with log_context(run_id=run_id, chaos=",".join(f.id for f in pipe.faults)):
        return [pipe.run_day(day, run_id) for day in days]


class ChaosLab:
    """Start chaos jobs one at a time and keep their state."""

    def __init__(self, settings: Settings, pipeline: PipelineFactory = default_pipeline) -> None:
        self.settings = settings
        self.pipeline = pipeline
        self.jobs: dict[str, ChaosJob] = {}
        self._lock = threading.Lock()
        self._threads: list[threading.Thread] = []

    def busy(self) -> ChaosJob | None:
        return next((j for j in self.jobs.values() if not j.done), None)

    def start(self, scenario: str, start: str | None = None, wait: bool = False) -> ChaosJob:
        fault = plan(self.settings, scenario, start)
        days = window_days(fault)
        with self._lock:
            running = self.busy()
            if running is not None:
                raise ChaosError(f"chaos job {running.id} ({running.scenario}) is still running", "busy")
            job = ChaosJob(
                id=uuid.uuid4().hex[:12], scenario=fault.id, dq=fault.scenario.dq,
                start=fault.start.isoformat(), days=[d.isoformat() for d in days], run_id=uuid.uuid4().hex,
            )  # fmt: skip
            self.jobs[job.id] = job
            self._trim()
        thread = threading.Thread(
            target=self._run, args=(job, fault, days), name=f"chaos-{job.id}", daemon=True
        )
        self._threads.append(thread)
        thread.start()
        if wait:
            thread.join()
        return job

    def get(self, job_id: str) -> ChaosJob:
        job = self.jobs.get(job_id)
        if job is None:
            raise ChaosError(f"no chaos job {job_id!r}", "not_found")
        return job

    def join(self, timeout: float | None = None) -> None:
        for t in list(self._threads):
            t.join(timeout)

    def _trim(self) -> None:
        finished = [j for j in self.jobs.values() if j.done]
        for j in sorted(finished, key=lambda j: j.created_at)[: max(0, len(self.jobs) - MAX_JOBS)]:
            del self.jobs[j.id]

    def _run(self, job: ChaosJob, fault: Fault, days: list[date]) -> None:
        job.status, job.started_at = "running", datetime.now(UTC)
        log.info("chaos job started", extra={"job": job.id, "scenario": job.scenario, "days": job.days})
        try:
            results = run_pipeline(self.pipeline(self.settings, [fault]), days, job.run_id)
            parts = [p for d in results for p in d.partitions]
            job.partitions = len(parts)
            job.rows_quarantined = sum(p.silver.counts.rows_quarantined for p in parts)
            job.blocked = [p.batch_id for p in parts if p.silver.status == "blocked"]
            spec = fault.source
            keys = [(p.batch_id, spec.parse_batch(p.batch_id)) for p in parts if p.source == spec.name]
            job.affected = [batch for batch, key in keys if key is not None and fault.covers(spec, key)]
            job.incident_ids = sorted({i for p in parts if p.record for i in p.record.opened})
            status = "succeeded"
        except Exception as exc:  # the job reports any failure; the API stays up
            job.error = f"{type(exc).__name__}: {exc}"
            status = "failed"
            log.exception("chaos job failed", extra={"job": job.id, "scenario": job.scenario})
        # The status goes last: a reader that sees a finished job also sees its end time (D-057).
        job.ended_at = datetime.now(UTC)
        job.status = status
        log.info("chaos job finished", extra={"job": job.id, "status": job.status})
