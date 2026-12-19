"""Test inputs for the pipelines: synthetic C-MAPSS-shaped files, a fake Open-Meteo API, settings.

The synthetic files have the raw NASA layout (26 space-separated values, two trailing spaces) and
values drawn inside the telemetry contract's ranges, so CI needs no download. They are generated,
never committed (the project never commits raw data, real or not).
"""

from __future__ import annotations

import random
from collections.abc import Callable, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any

import httpx

from pactline.config import Settings
from pactline.contracts.loader import load_contracts
from pactline.pipelines.core import Pipeline
from pactline.sources.cmapss import SENSOR_COLUMNS, SUBSETS
from pactline.sources.faults import Fault
from pactline.sources.weather import OpenMeteoClient, day_hours

ROOT = Path(__file__).resolve().parent.parent
ALTITUDES = (0, 10, 20, 25, 35, 42)
REGIME_OF = {0: "sea_level", 10: "alt_10k", 20: "alt_20k", 25: "alt_25k", 35: "alt_35k", 42: "alt_42k"}


def _ranges() -> tuple[dict[str, tuple[float, float]], dict[str, tuple[float, float]]]:
    obj = load_contracts(ROOT / "contracts")["engine_telemetry"].object("engine_telemetry")
    ranges = {
        p.name: (float(p.options["minimum"]), float(p.options["maximum"]))
        for p in obj.properties
        if p.name in SENSOR_COLUMNS and "minimum" in p.options
    }
    t2 = next(r for r in obj.quality if r.id == "tel_t2_regime_range").implementation or {}
    by_regime = {c["regime"]: (float(c["minimum"]), float(c["maximum"])) for c in t2["cases"]}
    return ranges, by_regime


def write_synthetic_cmapss(target: Path, engines_per_subset: int = 160, seed: int = 11) -> Path:
    """Write train_FD00x.txt files: 40-80 cycles per engine, smooth degradation plus noise."""
    target.mkdir(parents=True, exist_ok=True)
    ranges, t2_by_regime = _ranges()
    rng = random.Random(seed)  # noqa: S311 - reproducible test data, not security
    for fd in SUBSETS:
        multi = fd in {"FD002", "FD004"}
        lines = []
        for unit in range(1, engines_per_subset + 1):
            n = rng.randint(40, 80)
            for cycle in range(1, n + 1):
                alt = rng.choice(ALTITUDES) if multi else 0
                op1 = alt + rng.uniform(-0.004, 0.004)
                op2 = rng.uniform(0.0, 0.84) if multi else rng.uniform(-0.0006, 0.0006)
                values = []
                for col in SENSOR_COLUMNS:
                    if col == "t2_fan_inlet_temp_r":
                        lo, hi = t2_by_regime[REGIME_OF[alt]]
                        values.append(round((lo + hi) / 2, 2))
                        continue
                    lo, hi = ranges[col]
                    wear = cycle / n
                    v = lo + (hi - lo) * (0.45 + 0.05 * wear) + rng.gauss(0, (hi - lo) * 0.003)
                    values.append(round(min(max(v, lo), hi), 4))
                raw = [unit, cycle, round(op1, 4), round(op2, 4), 100.0, *values]
                lines.append(" ".join(str(v) for v in raw) + "  ")
        (target / f"train_{fd}.txt").write_text("\n".join(lines) + "\n")
    return target


def weather_transport(
    fail_first: int = 0, status: int = 503, always: int | None = None, calls: list[str] | None = None
) -> httpx.MockTransport:
    """Fake archive API: plausible values; `fail_first` transient errors, or `always` one status."""
    seen = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["n"] += 1
        if calls is not None:
            calls.append(str(request.url))
        if always is not None:
            return httpx.Response(always, text="unavailable")
        if seen["n"] <= fail_first:
            return httpx.Response(status, text="try again")
        day = date.fromisoformat(request.url.params["start_date"])
        hours = day_hours(day)
        locs = []
        for b in range(3):
            locs.append(
                {
                    "latitude": 0.0,
                    "longitude": 0.0,
                    "hourly": {
                        "time": hours,
                        "temperature_2m": [round(5.0 + 10 * b + 0.4 * h, 1) for h in range(24)],
                        "relative_humidity_2m": [float(40 + b * 10)] * 24,
                    },
                }
            )
        return httpx.Response(200, json=locs)

    return httpx.MockTransport(handler)


def fixed_clock() -> datetime:
    return datetime(2026, 3, 5, 12, 0, 0)


def make_settings(root: Path, cmapss: Path, days: int = 3, **extra: Any) -> Settings:
    values: dict[str, Any] = {
        "warehouse_path": root / "warehouse" / "pactline.duckdb",
        "landing_url": str(root / "landing"),
        "cmapss_dir": cmapss,
        "contracts_dir": ROOT / "contracts",
        "dbt_project_dir": ROOT / "transform",
        "sim_days": days,
        # Module-scoped pipelines outlive the per-test store: give each its own.
        "metadata_url": f"sqlite:///{root / 'metadata.sqlite'}",
    }
    return Settings(**(values | extra))


def store_rows(settings: Settings, sql: str, params: dict[str, Any] | None = None) -> list[tuple[Any, ...]]:
    """Rows of a query on the metadata store (run records, checks, incidents)."""
    from sqlalchemy import text

    from pactline.store.db import ready_engine

    with ready_engine(settings).connect() as con:
        return [tuple(r) for r in con.execute(text(sql), params or {})]


def make_pipeline(
    root: Path,
    cmapss: Path,
    days: int = 3,
    transport: httpx.BaseTransport | None = None,
    clock: Callable[[], datetime] = fixed_clock,
    faults: Sequence[Fault] = (),
    **extra: Any,
) -> Pipeline:
    client = OpenMeteoClient(transport=transport or weather_transport(), backoff_s=0, clock=clock)
    return Pipeline(make_settings(root, cmapss, days, **extra), client, faults)
