"""Seeded fault injection for the simulated sources (DQ-04 to DQ-11, DQ-19; test plan §3).

Off by default. A fault changes what a source *delivers* for a window of partitions; everything
downstream (bronze, the engine, SLAs, gold) runs unchanged, so a scenario exercises exactly the
code a real incident would. The Chaos Lab (Stage 8) drives the same scenarios.

    pactline pipeline run --days 3 --fault dq06-unit-switch@2026-01-02T10

Each scenario states the outcome the tests assert. Engine choices are deterministic (derived from
the seeded fleet plan), so the same fault on the same partition always hits the same rows.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

from pactline.pipelines.specs import REGISTRY, TELEMETRY, WORK_ORDERS, Grain, SourceSpec


class FaultError(ValueError):
    pass


@dataclass(frozen=True)
class Scenario:
    id: str
    dq: str
    source: SourceSpec
    partitions: int  # window length in partitions (hours or days)
    summary: str
    expected: str


SCENARIOS = {
    s.id: s
    for s in (
        Scenario("dq04-new-column", "DQ-04", TELEMETRY, 1, "Gateway adds an optional sensor column",
                 "Bronze gains the column; schema drift recorded (non-blocking); rows load"),
        Scenario("dq05-missing-column", "DQ-05", TELEMETRY, 1, "Gateway drops the required T50 column",
                 "Batch blocked by the schema check; critical incident candidate"),
        Scenario("dq06-unit-switch", "DQ-06", TELEMETRY, 1, "Gateway sends T50 in degrees Celsius",
                 "Every row of the window quarantined by the T50 range rule"),
        Scenario("dq07-stuck-sensor", "DQ-07", TELEMETRY, 144, "One engine's bleed enthalpy freezes",
                 "From the 30th repeated value on, that engine's rows are quarantined as stuck"),
        Scenario("dq08-duplicate-batch", "DQ-08", TELEMETRY, 1, "Gateway delivers the hour twice",
                 "The second copy is deduplicated and counted; nothing quarantined"),
        Scenario("dq09-outage", "DQ-09", TELEMETRY, 6, "Gateway outage: nothing delivered for 6 hours",
                 "Freshness SLA breached during the outage; the backlog arrives in the next hour"),
        Scenario("dq10-volume-drop", "DQ-10", TELEMETRY, 1, "80% of the hour's rows never arrive",
                 "The volume (rowCount) check fails; the rows that did arrive load"),
        Scenario("dq11-missing-engine", "DQ-11", REGISTRY, 1, "One engine is missing from the day's registry",
                 "That engine's telemetry and work orders for the day are quarantined by the foreign key"),
        Scenario("dq16-cycle-reset", "DQ-16", TELEMETRY, 1, "One engine's cycle counter resets to 1 mid-life",
                 "The reset rows are quarantined by the monotonic cycle rule; the quarantine shows which engine"),
        Scenario("dq17-late-beyond-window", "DQ-17", TELEMETRY, 1,
                 "One engine's rows arrive 8 hours after their event time (window: 6 h)",
                 "Those rows are quarantined as late instead of being dropped"),
        Scenario("dq18-t50-spike", "DQ-18", TELEMETRY, 1,
                 "A single-cycle T50 spike of +150 degrees R on one engine (needs 20 earlier cycles)",
                 "The rate-of-change rule quarantines that row only"),
        Scenario("dq19-type-change", "DQ-19", TELEMETRY, 1, "Gateway sends T50 as text",
                 "Batch blocked before bronze (type change); critical incident candidate"),
        Scenario("cmms-new-type", "demo", WORK_ORDERS, 1, "The CMMS starts sending a new work-order type",
                 "Those change records are quarantined by the enum rule until the contract allows the type"),
    )
}  # fmt: skip

STUCK_COLUMN = "htbleed_bleed_enthalpy"
T50 = "t50_lpt_outlet_temp_r"
LATE_BY_HOURS = 8  # beyond the telemetry contract's 6 h lateness window
SPIKE_R = 150  # DQ-18: about 40 times the median cycle-to-cycle change (profiling-cmapss.md)
# Scenarios that need one engine chosen (deterministically) from the fleet plan.
ONE_ENGINE = {"dq07-stuck-sensor", "dq16-cycle-reset", "dq17-late-beyond-window", "dq18-t50-spike"}


@dataclass(frozen=True)
class Fault:
    scenario: Scenario
    start: datetime | date  # first partition key of the window
    engine: str | None = None  # resolved by the pipeline for engine-specific scenarios
    value: float | None = None  # the frozen value for dq07

    @property
    def id(self) -> str:
        return self.scenario.id

    @property
    def source(self) -> SourceSpec:
        return self.scenario.source

    @property
    def end(self) -> datetime | date:
        """First partition key after the window."""
        step = timedelta(hours=1) if self.source.grain is Grain.HOURLY else timedelta(days=1)
        return self.start + step * self.scenario.partitions

    def covers(self, spec: SourceSpec, key: datetime | date) -> bool:
        return spec is self.source and self.start <= key < self.end

    def resolved(self, engine: str | None, value: float | None = None) -> Fault:
        return replace(self, engine=engine, value=value)

    def wrap(self, sql: str) -> str:
        """The delivered rows for one partition inside the window."""
        sid = self.scenario.id
        if sid == "dq04-new-column":
            return f"SELECT *, round(CAST(cycle AS DOUBLE) / 1000, 3) AS t99_vibration_ips FROM ({sql})"
        if sid == "dq05-missing-column":
            return f"SELECT * EXCLUDE ({T50}) FROM ({sql})"
        if sid == "dq06-unit-switch":
            return f"SELECT * REPLACE (round({T50} - 459.67, 2) AS {T50}) FROM ({sql})"
        if sid == "dq07-stuck-sensor":
            return (
                f"SELECT * REPLACE (CASE WHEN engine_serial = '{self._engine()}' THEN {float(self.value or 0)} "
                f"ELSE {STUCK_COLUMN} END AS {STUCK_COLUMN}) FROM ({sql})"
            )
        if sid == "dq10-volume-drop":
            return f"SELECT * FROM ({sql}) WHERE u('vol:' || engine_serial || ':' || cycle) < 0.2"
        if sid == "dq11-missing-engine":
            return f"SELECT * FROM ({sql}) WHERE engine_serial <> '{self._engine()}'"
        if sid == "dq16-cycle-reset":
            e = self._engine()
            return (
                f"SELECT * REPLACE (CASE WHEN engine_serial = '{e}' THEN cycle - (SELECT min(cycle) FROM ({sql}) "
                f"WHERE engine_serial = '{e}') + 1 ELSE cycle END AS cycle) FROM ({sql})"
            )
        if sid == "dq17-late-beyond-window":
            return (
                f"SELECT * REPLACE (CASE WHEN engine_serial = '{self._engine()}' THEN event_time - INTERVAL "
                f"{LATE_BY_HOURS} HOUR ELSE event_time END AS event_time) FROM ({sql})"
            )
        if sid == "dq18-t50-spike":
            e = self._engine()
            return (
                f"SELECT * REPLACE (CASE WHEN engine_serial = '{e}' AND cycle = (SELECT min(cycle) FROM ({sql}) "
                f"WHERE engine_serial = '{e}') THEN {T50} + {SPIKE_R} ELSE {T50} END AS {T50}) FROM ({sql})"
            )
        if sid == "dq19-type-change":
            return f"SELECT * REPLACE (CAST({T50} AS VARCHAR) AS {T50}) FROM ({sql})"
        if sid == "cmms-new-type":
            return (
                "SELECT * REPLACE (CASE WHEN work_order_type = 'routine_inspection' THEN 'oil_analysis' "
                f"ELSE work_order_type END AS work_order_type) FROM ({sql})"
            )
        return sql  # dq08 and dq09 change delivery, not content (see `Pipeline.land`)

    def _engine(self) -> str:
        if not self.engine or not self.engine.replace("-", "").isalnum():
            raise FaultError(f"{self.id} needs a resolved engine serial")
        return self.engine


def parse(text: str, default_day: date) -> Fault:
    """`ID[@START]`; START is a day (`2026-01-02`) or, for hourly sources, an hour
    (`2026-01-02T10`). Without START: the default day, at 10:00 for hourly sources."""
    sid, _, when = text.partition("@")
    scenario = SCENARIOS.get(sid)
    if scenario is None:
        raise FaultError(f"unknown fault {sid!r}; one of: {', '.join(SCENARIOS)}")
    hourly = scenario.source.grain is Grain.HOURLY
    try:
        if not when:
            start: datetime | date = (
                datetime.combine(default_day, datetime.min.time()) + timedelta(hours=10)
                if hourly
                else default_day
            )
        elif "T" in when:
            start = datetime.strptime(when, "%Y-%m-%dT%H")
        else:
            day = date.fromisoformat(when)
            start = datetime.combine(day, datetime.min.time()) + timedelta(hours=10) if hourly else day
    except ValueError as exc:
        raise FaultError(f"bad fault start {when!r}: use YYYY-MM-DD or YYYY-MM-DDTHH") from exc
    if not hourly and isinstance(start, datetime):
        start = start.date()
    return Fault(scenario, start)


__all__ = ["SCENARIOS", "Fault", "FaultError", "Scenario", "parse"]
