"""One place that knows how to load a partition: landing -> bronze -> silver/quarantine.

Dagster assets (`pipelines.definitions`) and the `pactline pipeline` CLI both call this, so the
orchestrated and the scripted path run the same code. Partitions of a day load in dependency
order: registry, work orders and weather first, then the 24 telemetry hours (telemetry and work
orders check engines against that day's registry snapshot).
"""

from __future__ import annotations

import contextlib
import json
import logging
import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb

from pactline.config import Settings, get_settings
from pactline.contracts.loader import load_contracts
from pactline.contracts.models import Contract
from pactline.engine.runner import RunCounts, RunResult
from pactline.engine.schema import SchemaFinding
from pactline.engine.sql import q, qualified
from pactline.engine.warehouse import ensure_layers
from pactline.logs import log_context
from pactline.monitoring import sla
from pactline.monitoring.signals import IncidentCandidate, incident_candidates
from pactline.pipelines.layers import BronzeResult, SchemaChangeError, load_bronze, load_silver
from pactline.pipelines.specs import REGISTRY, SOURCES, TELEMETRY, WEATHER, WORK_ORDERS, Grain, SourceSpec
from pactline.sources import weather
from pactline.sources.faults import ONE_ENGINE, STUCK_COLUMN, Fault
from pactline.sources.landing import Landing
from pactline.sources.simulation import SimConfig, Simulation, get_simulation
from pactline.store import db as store_db
from pactline.store.runs import RecordedRun, record_run

log = logging.getLogger(__name__)

WEATHER_COLUMNS = (
    ("base_code", "VARCHAR"),
    ("observed_at", "TIMESTAMP"),
    ("temperature_2m_c", "DOUBLE"),
    ("relative_humidity_2m_pct", "DOUBLE"),
    ("source_fetched_at", "TIMESTAMP"),
)
# Columns that differ between two runs of the same partition by design (run ids, wall-clock times).
RUN_VOLATILE = ("_run_id", "_quarantined_at", "_ingested_at", "_replay_run_id")


class PartitionError(ValueError):
    pass


@dataclass
class PartitionResult:
    source: str
    key: str
    batch_id: str
    landed: list[str]
    bronze: BronzeResult
    silver: RunResult
    run_id: str
    sla: list[sla.SlaResult] = field(default_factory=list)
    incidents: list[IncidentCandidate] = field(default_factory=list)
    record: RecordedRun | None = None


@dataclass
class Enforced:
    silver: RunResult
    sla: list[sla.SlaResult]
    incidents: list[IncidentCandidate]
    record: RecordedRun


@dataclass
class DayResult:
    day: date
    partitions: list[PartitionResult] = field(default_factory=list)


Key = datetime | date


class Pipeline:
    def __init__(
        self,
        settings: Settings | None = None,
        weather_client: weather.OpenMeteoClient | None = None,
        faults: Sequence[Fault] = (),
    ) -> None:
        self.settings = settings or get_settings()
        self.faults = list(faults)
        self._resolved = False
        s = self.settings
        self.landing = Landing(s.landing_url)
        self.sim_config = SimConfig(seed=s.sim_seed, start=s.sim_start, days=s.sim_days)
        self.weather = weather_client or weather.OpenMeteoClient(s.weather_url)
        self._contracts: dict[str, Contract] = {}

    # ---------------------------------------------------------------- helpers
    def contract(self, spec: SourceSpec) -> Contract:
        """The contract for a source, loaded with all contracts so relationships resolve."""
        if not self._contracts:
            self._contracts = load_contracts(Path(self.settings.contracts_dir))
        try:
            return self._contracts[spec.name]
        except KeyError:
            raise PartitionError(f"no contract defines object {spec.name!r}") from None

    def simulation(self) -> Simulation:
        return get_simulation(str(Path(self.settings.cmapss_dir).resolve()), self.sim_config)

    @contextlib.contextmanager
    def connect(self) -> Iterator[duckdb.DuckDBPyConnection]:
        path = Path(self.settings.warehouse_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        con = duckdb.connect(str(path))
        try:
            con.execute(f"SET memory_limit = '{self.settings.duckdb_memory_limit}'")
            yield con
        finally:
            con.close()

    def ensure_tables(self) -> None:
        """Create every contract's silver and quarantine tables, so gold builds even before a
        source has delivered anything (dbt sources must exist)."""
        with self.connect() as con:
            for spec in SOURCES.values():
                ensure_layers(con, self.contract(spec).object(spec.name))

    def keys(self, spec: SourceSpec, start: date, days: int) -> list[Key]:
        day_keys = [start + timedelta(days=d) for d in range(days)]
        for d in day_keys:
            self._check_day(d)
        if spec.grain is Grain.DAILY:
            return list(day_keys)
        return [datetime(d.year, d.month, d.day) + timedelta(hours=h) for d in day_keys for h in range(24)]

    def _check_day(self, day: date) -> None:
        c = self.sim_config
        if not c.start <= day < c.start + timedelta(days=c.days):
            raise PartitionError(
                f"{day} is outside the simulated calendar {c.start} .. {c.start + timedelta(days=c.days - 1)}"
            )

    @staticmethod
    def as_of(key: Key) -> date:
        return key.date() if isinstance(key, datetime) else key

    # ---------------------------------------------------------------- landing
    def _faults(self) -> list[Fault]:
        """Faults with their engine-specific details resolved from the fleet plan (deterministic)."""
        if not self._resolved:
            sim = self.simulation() if self.faults else None
            out = []
            for f in self.faults:
                if f.id in ONE_ENGINE and sim is not None and isinstance(f.start, datetime):
                    end = f.end if isinstance(f.end, datetime) else f.start
                    pick = sim.most_flown_engine if f.id == "dq18-t50-spike" else sim.busiest_engine
                    engine = pick(f.start, end, "FD001")
                    value = None
                    if f.id == "dq07-stuck-sensor" and engine:
                        value = sim.first_value(engine, STUCK_COLUMN, f.start)
                    out.append(f.resolved(engine, value))
                elif f.id == "dq11-missing-engine" and sim is not None:
                    start = datetime.combine(self.as_of(f.start), datetime.min.time())
                    out.append(f.resolved(sim.busiest_engine(start, start + timedelta(days=1))))
                else:
                    out.append(f)
            self.faults, self._resolved = out, True
        return self.faults

    def land(self, spec: SourceSpec, key: Key) -> list[str]:
        """Write the partition's raw files to landing (idempotent: same bytes every time)."""
        self._check_day(self.as_of(key))
        batch = spec.batch_id(key)
        folder = spec.landing_dir(key)
        if spec is WEATHER:
            rel = f"{folder}/{batch}.json"
            if not self.landing.exists(rel):  # never re-fetch: the landed file is the record
                doc = self.weather.fetch_day(self.as_of(key))
                self.landing.write_bytes(rel, weather.to_bytes(doc))
            return [rel]
        faults = [f for f in self._faults() if f.covers(spec, key)]
        ids = {f.id for f in faults}
        main, again = f"{folder}/{batch}.parquet", f"{folder}/{batch}.r1.parquet"
        if "dq09-outage" in ids:  # the gateway delivers nothing; a rerun removes an earlier delivery
            for rel in (main, again):
                self.landing.remove(rel)
            return []
        sim = self.simulation()
        params: dict[str, object]
        if spec is TELEMETRY:
            backlog = next(
                (f for f in self._faults() if f.id == "dq09-outage" and f.source is spec and f.end == key),
                None,
            )
            sql = sim.telemetry_sql(backlog=backlog is not None)
            params = {"hour": key}
            if backlog is not None:
                params["from"] = backlog.start
            redelivered = isinstance(key, datetime) and sim.is_redelivered(key)
            redelivered = redelivered or "dq08-duplicate-batch" in ids
        elif spec is REGISTRY:
            sql, params, redelivered = sim.registry_sql(), {"day": key, "start": self.sim_config.start}, False
        elif spec is WORK_ORDERS:
            sql, params, redelivered = sim.work_orders_sql(), {"day": key}, False
        else:  # pragma: no cover - every spec is handled above
            raise PartitionError(f"unknown source {spec.name}")
        for f in faults:
            sql = f.wrap(sql)
        data = sim.render(sql, params)
        rels = [main, again] if redelivered else [main]  # a second copy: the gateway sent it twice (DQ-08)
        if not redelivered:
            self.landing.remove(again)
        for rel in rels:
            self.landing.write_bytes(rel, data)
        return rels

    def landed_files(self, spec: SourceSpec, key: Key) -> list[str]:
        batch = spec.batch_id(key)
        return [
            r
            for r in self.landing.files(spec.landing_dir(key))
            if r.rsplit("/", 1)[-1].startswith(batch + ".")
        ]

    # ---------------------------------------------------------------- bronze and silver
    def bronze(self, con: duckdb.DuckDBPyConnection, spec: SourceSpec, key: Key) -> BronzeResult:
        rels = self.landed_files(spec, key)
        if not rels:
            raise PartitionError(f"nothing landed for {spec.name} {spec.batch_id(key)}; land it first")
        if spec is WEATHER:
            doc = json.loads(self.landing.read_bytes(rels[0]))
            return load_bronze(
                con, spec, spec.batch_id(key), self.landing, rels, weather.rows(doc), WEATHER_COLUMNS
            )
        return load_bronze(con, spec, spec.batch_id(key), self.landing, rels)

    def silver(self, con: duckdb.DuckDBPyConnection, spec: SourceSpec, key: Key, run_id: str) -> RunResult:
        return load_silver(con, self.contract(spec), spec, spec.batch_id(key), self.as_of(key), run_id)

    def enforce(self, con: duckdb.DuckDBPyConnection, spec: SourceSpec, key: Key, run_id: str) -> Enforced:
        """Enforce the contract on a partition already in bronze, check its SLAs, record the run in
        in the metadata store, which opens or updates incidents. A batch that was not delivered, or whose latest
        delivery changed a column's type, is recorded (and alerted) without touching what an
        earlier run published. The CLI and the Dagster assets both end here."""
        store_db.ready_engine(self.settings)  # fail before writing silver if runs cannot be recorded
        contract = self.contract(spec)
        obj = contract.object(spec.name)
        batch = spec.batch_id(key)
        if not self.landed_files(spec, key):
            silver = RunResult(run_id, contract.id, contract.version, spec.name, batch, "no_delivery",
                               RunCounts(), dataset_results=sla.missing_delivery(obj))  # fmt: skip
            log.warning("no delivery for the partition", extra={"table": spec.name})
        else:
            try:
                silver = self.silver(con, spec, key, run_id)
            except SchemaChangeError as exc:
                silver = _blocked_by_type_change(run_id, contract.id, contract.version, batch, exc)
        checks = sla.freshness(con, contract, obj, spec.window_end(key), up_to_batch=batch)
        checks += sla.volume(silver.dataset_results)
        recorded = record_run(self.settings, silver, "load", checks)
        if silver.status == "blocked":
            log.error("batch blocked by schema checks", extra={"findings": len(silver.schema_findings)})
        return Enforced(silver, checks, incident_candidates(silver, checks), recorded)

    def run_partition(self, spec: SourceSpec, key: Key, run_id: str | None = None) -> PartitionResult:
        """Land, load bronze, then `enforce`."""
        run_id = run_id or uuid.uuid4().hex
        batch = spec.batch_id(key)
        with log_context(run_id=run_id, partition=batch, source=spec.name):
            landed = self.land(spec, key)
            with self.connect() as con:
                bronze = BronzeResult(batch, (), 0)
                # A type change is recorded with the delivery; `enforce` reports the block.
                with contextlib.suppress(SchemaChangeError):
                    if landed:
                        bronze = self.bronze(con, spec, key)
                done = self.enforce(con, spec, key, run_id)
        return PartitionResult(
            spec.name,
            str(key),
            batch,
            landed,
            bronze,
            done.silver,
            run_id,
            done.sla,
            done.incidents,
            done.record,
        )

    def run_day(self, day: date, run_id: str | None = None) -> DayResult:
        out = DayResult(day)
        for spec in (REGISTRY, WORK_ORDERS, WEATHER):
            out.partitions.append(self.run_partition(spec, day, run_id))
        for hour in self.keys(TELEMETRY, day, 1):
            out.partitions.append(self.run_partition(TELEMETRY, hour, run_id))
        return out

    def run_days(self, start: date, days: int, run_id: str | None = None) -> list[DayResult]:
        """Incremental order: day by day, each day's sources in dependency order."""
        self.ensure_tables()
        return [self.run_day(start + timedelta(days=d), run_id) for d in range(days)]


def _blocked_by_type_change(
    run_id: str, contract_id: str, version: str, batch: str, exc: SchemaChangeError
) -> RunResult:
    finding = SchemaFinding(
        f"{exc.table}.{exc.column}:schema.type_mismatch", "type_mismatch", exc.column, True,
        f"{exc.column} arrived as {exc.now}; bronze holds {exc.was} (blocked before bronze)",
    )  # fmt: skip
    return RunResult(
        run_id, contract_id, version, exc.table, batch, "blocked", RunCounts(), schema_findings=[finding]
    )


def fingerprint(
    con: duckdb.DuckDBPyConnection, schema: str, table: str, exclude: tuple[str, ...] = ()
) -> str:
    """Order-independent SHA-256 of a table's content, leaving out `exclude` columns
    (DQ-01/DQ-02 compare these). Empty or missing tables hash to a fixed value."""
    cols = [
        str(r[0])
        for r in con.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = $s AND table_name = $t "
            "AND table_catalog = current_database() ORDER BY column_name",
            {"s": schema, "t": table},
        ).fetchall()
        if str(r[0]) not in exclude
    ]
    if not cols:
        return "absent"
    payload = ", ".join(f"{q(c)} := {q(c)}" for c in cols)
    row = con.execute(
        f"SELECT count(*), sha256(coalesce(string_agg(h, '' ORDER BY h), '')) FROM "
        f"(SELECT sha256(to_json(struct_pack({payload}))) AS h FROM {qualified(schema, table)})"
    ).fetchone()
    return f"{row[0]}:{row[1]}" if row else "absent"


def layer_fingerprints(con: duckdb.DuckDBPyConnection, schemas: tuple[str, ...]) -> dict[str, str]:
    tables = con.execute(
        "SELECT table_schema, table_name FROM information_schema.tables WHERE table_catalog = current_database() "
        "AND table_schema IN (SELECT unnest($s)) ORDER BY 1, 2",
        {"s": list(schemas)},
    ).fetchall()
    return {f"{s}.{t}": fingerprint(con, str(s), str(t), RUN_VOLATILE) for s, t in tables}


__all__ = ["SOURCES", "Pipeline", "fingerprint", "layer_fingerprints"]
