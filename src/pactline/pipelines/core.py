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
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb

from pactline.config import Settings, get_settings
from pactline.contracts.loader import load_contracts
from pactline.contracts.models import Contract
from pactline.engine.runner import RunResult
from pactline.engine.sql import q, qualified
from pactline.engine.warehouse import ensure_layers
from pactline.logs import log_context
from pactline.pipelines.layers import BronzeResult, load_bronze, load_silver
from pactline.pipelines.specs import REGISTRY, SOURCES, TELEMETRY, WEATHER, WORK_ORDERS, Grain, SourceSpec
from pactline.sources import weather
from pactline.sources.landing import Landing
from pactline.sources.simulation import SimConfig, Simulation, get_simulation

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
    ) -> None:
        self.settings = settings or get_settings()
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
        sim = self.simulation()
        if spec is TELEMETRY:
            data = sim.render(sim.telemetry_sql(), {"hour": key})
            rels = [f"{folder}/{batch}.parquet"]
            if isinstance(key, datetime) and sim.is_redelivered(key):
                rels.append(f"{folder}/{batch}.r1.parquet")  # the gateway sent the batch twice (DQ-08)
        elif spec is REGISTRY:
            data = sim.render(sim.registry_sql(), {"day": key, "start": self.sim_config.start})
            rels = [f"{folder}/{batch}.parquet"]
        elif spec is WORK_ORDERS:
            data = sim.render(sim.work_orders_sql(), {"day": key})
            rels = [f"{folder}/{batch}.parquet"]
        else:  # pragma: no cover - every spec is handled above
            raise PartitionError(f"unknown source {spec.name}")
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

    def run_partition(self, spec: SourceSpec, key: Key, run_id: str | None = None) -> PartitionResult:
        run_id = run_id or uuid.uuid4().hex
        batch = spec.batch_id(key)
        with log_context(run_id=run_id, partition=batch, source=spec.name):
            landed = self.land(spec, key)
            with self.connect() as con:
                bronze = self.bronze(con, spec, key)
                silver = self.silver(con, spec, key, run_id)
            if silver.status == "blocked":
                log.error("batch blocked by schema checks", extra={"findings": len(silver.schema_findings)})
        return PartitionResult(spec.name, str(key), batch, landed, bronze, silver, run_id)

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
