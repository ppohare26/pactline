"""The four data products and how each is partitioned, named and landed (data-sources §1-§4).

Batch ids sort in time order, which the engine's partition scope relies on (`engine.scope`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum


class Grain(StrEnum):
    HOURLY = "hourly"
    DAILY = "daily"


@dataclass(frozen=True)
class SourceSpec:
    name: str  # contract object name = warehouse table name
    contract_file: str
    grain: Grain
    batch_prefix: str
    landing_prefix: str
    file_format: str  # parquet | json
    fk_snapshot: str | None = None  # relationship target restricted to its latest snapshot

    def batch_id(self, key: datetime | date) -> str:
        if self.grain is Grain.HOURLY:
            if not isinstance(key, datetime):
                raise TypeError(f"{self.name} is hourly; its partition key is a datetime")
            return f"{self.batch_prefix}-{key:%Y%m%dT%H}"
        return f"{self.batch_prefix}-{key:%Y%m%d}"

    def landing_dir(self, key: datetime | date) -> str:
        return f"{self.landing_prefix}/{key:%Y-%m-%d}"

    def parse_batch(self, batch_id: str) -> datetime | date | None:
        """The partition key of one of this source's batch ids, or None if it is not one."""
        prefix, _, stamp = batch_id.partition("-")
        if prefix != self.batch_prefix:
            return None
        try:
            if self.grain is Grain.HOURLY:
                return datetime.strptime(stamp, "%Y%m%dT%H")
            return datetime.strptime(stamp, "%Y%m%d").date()
        except ValueError:
            return None

    def window_end(self, key: datetime | date) -> datetime:
        """The end of the partition's window: the as-of time for its SLA checks."""
        start = key if isinstance(key, datetime) else datetime(key.year, key.month, key.day)
        return start + (timedelta(hours=1) if self.grain is Grain.HOURLY else timedelta(days=1))


TELEMETRY = SourceSpec(
    "engine_telemetry",
    "engine_telemetry.odcs.yaml",
    Grain.HOURLY,
    "GW",
    "gateway/engine_telemetry",
    "parquet",
    fk_snapshot="asset_registry",
)
REGISTRY = SourceSpec(
    "asset_registry", "asset_registry.odcs.yaml", Grain.DAILY, "REG", "registry/asset_registry", "parquet"
)
WORK_ORDERS = SourceSpec(
    "work_orders",
    "work_orders.odcs.yaml",
    Grain.DAILY,
    "WOX",
    "cmms/work_orders",
    "parquet",
    fk_snapshot="asset_registry",
)
WEATHER = SourceSpec(
    "weather_hourly", "weather_hourly.odcs.yaml", Grain.DAILY, "WX", "open-meteo/weather_hourly", "json"
)

SOURCES = {s.name: s for s in (REGISTRY, WORK_ORDERS, WEATHER, TELEMETRY)}
SNAPSHOT_COLUMN = {"asset_registry": "snapshot_date"}
