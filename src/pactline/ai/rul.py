"""Data-quality impact experiment (FR-25, T-EXP-001): RUL error with and without Pactline.

Three runs of the same seeded simulation over the real NASA C-MAPSS trajectories:

* `clean`: no faults. Its held-out engines are the test set for every arm.
* `with_pactline`: sensor faults injected and enforced as usual (bad rows are quarantined).
* `without_pactline`: the same faulted warehouse with every quarantined telemetry row put back in
  silver, and gold rebuilt with `dbt run` (no tests): what gold looks like when nothing checks.

The faults change sensor values only (DQ-06 unit switch, DQ-07 stuck sensor, DQ-18 spike), at
hours drawn from the seed. Faults that break keys or block a batch are left out: without
enforcement they break gold's own build instead of degrading its features, so the arms could not
be compared.

For each model seed the labelled engines are split by a seeded hash into train and test (the same
split for every arm); a gradient-boosted regressor (scikit-learn) is trained on the arm's gold
`ml_rul_features` for the train engines and scored on the clean gold rows of the test engines.
RUL is capped (piecewise-linear target, common for C-MAPSS). The difference is reported as
measured, whatever it is.
"""

from __future__ import annotations

import hashlib
import json
import random
import shutil
import statistics
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
from pydantic import SecretStr

from pactline.config import Settings
from pactline.pipelines import gold
from pactline.pipelines.core import Pipeline
from pactline.pipelines.specs import REGISTRY, TELEMETRY, WORK_ORDERS
from pactline.sources import faults
from pactline.sources.faults import Fault

SENSORS = ("t24", "t30", "t50", "p30", "ps30", "phi", "bpr", "htbleed")
FEATURES = tuple(f"{s}_{k}" for s in SENSORS for k in ("mean_10", "slope_20"))
ARMS = ("clean", "with_pactline", "without_pactline")


class ExperimentError(RuntimeError):
    pass


@dataclass(frozen=True)
class ExperimentConfig:
    days: int = 60
    start: date = date(2026, 1, 1)
    sim_seed: int = 7  # simulation and fault schedule: the same for every arm
    model_seeds: tuple[int, ...] = (0, 1, 2, 3, 4)
    unit_switch_share: float = 0.05  # share of hours (from day 2) with a DQ-06 window
    spikes: int = 40  # DQ-18 windows
    stuck: int = 3  # DQ-07 windows (144 h each)
    test_share: float = 0.3
    rul_cap: int = 125

    def fault_specs(self) -> list[str]:
        """`ID@HOUR` texts, drawn from `sim_seed`. Day 1 stays clean (rules need history)."""
        rng = random.Random(self.sim_seed)  # noqa: S311  # nosec B311 - a reproducible schedule
        first = datetime.combine(self.start, datetime.min.time()) + timedelta(days=1)
        hours = [first + timedelta(hours=h) for h in range((self.days - 1) * 24)]
        if not hours:
            return []
        n_switch = round(self.unit_switch_share * len(hours))
        picks = rng.sample(hours, min(len(hours), n_switch + self.spikes))
        switch, spike = sorted(picks[:n_switch]), sorted(picks[n_switch:])
        late = [h for h in hours if h + timedelta(hours=144) <= hours[-1]] or hours
        stuck = sorted(rng.sample(late, min(len(late), self.stuck)))
        fmt = "%Y-%m-%dT%H"
        return ([f"dq06-unit-switch@{h:{fmt}}" for h in switch] + [f"dq18-t50-spike@{h:{fmt}}" for h in spike]
                + [f"dq07-stuck-sensor@{h:{fmt}}" for h in stuck])  # fmt: skip


def arm_settings(base: Settings, work: Path, arm: str, config: ExperimentConfig) -> Settings:
    root = work / arm
    return base.model_copy(
        update={
            "warehouse_path": root / "warehouse" / "pactline.duckdb",
            "landing_url": str(root / "landing"),
            "metadata_url": SecretStr(f"sqlite:///{root / 'metadata.sqlite'}"),
            "sim_seed": config.sim_seed,
            "sim_start": config.start,
            "sim_days": config.days,
            "alert_webhook_url": None,  # an experiment never alerts anyone
            "anomaly_enabled": True,
        }
    )


def run_pipeline(settings: Settings, fault_list: Sequence[Fault], days: int, start: date) -> None:
    """Registry, work orders and telemetry, day by day (weather is not a feature: no network)."""
    Path(settings.warehouse_path).parent.mkdir(parents=True, exist_ok=True)  # SQLite store sits beside it
    pipe = Pipeline(settings, faults=fault_list)
    pipe.ensure_tables()
    for d in range(days):
        day = start + timedelta(days=d)
        for spec in (REGISTRY, WORK_ORDERS):
            pipe.run_partition(spec, day)
        for hour in pipe.keys(TELEMETRY, day, 1):
            pipe.run_partition(TELEMETRY, hour)


def release_quarantine(settings: Settings) -> int:
    """Without Pactline: every quarantined telemetry row goes to silver as it arrived."""
    con = duckdb.connect(str(settings.warehouse_path))
    try:
        cols = [
            r[0] for r in con.execute("SELECT column_name FROM (DESCRIBE silver.engine_telemetry)").fetchall()
        ]
        listed = ", ".join(f'"{c}"' for c in cols)
        row = con.execute("SELECT count(*) FROM quarantine.engine_telemetry").fetchone()
        con.execute(
            f"INSERT INTO silver.engine_telemetry ({listed}) SELECT {listed} FROM quarantine.engine_telemetry"
        )
        return int(row[0]) if row else 0
    finally:
        con.close()


def features(settings: Settings) -> list[dict[str, Any]]:
    con = duckdb.connect(str(settings.warehouse_path), read_only=True)
    try:
        cols = ", ".join(("engine_serial", "cycle", "rul_cycles", *FEATURES))
        cur = con.execute(
            f"SELECT {cols} FROM gold.ml_rul_features WHERE rul_cycles IS NOT NULL ORDER BY 1, 2"
        )
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r, strict=True)) for r in cur.fetchall()]
    finally:
        con.close()


def is_test(engine: str, seed: int, share: float) -> bool:
    h = int(hashlib.sha256(f"{seed}:{engine}".encode()).hexdigest()[:8], 16)
    return h / 0xFFFFFFFF < share


@dataclass
class ArmScore:
    arm: str
    rmse: list[float] = field(default_factory=list)
    mae: list[float] = field(default_factory=list)
    train_rows: list[int] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        def ms(xs: list[float]) -> dict[str, float]:
            return {"mean": round(statistics.fmean(xs), 3), "std": round(statistics.pstdev(xs), 3)}

        return {
            "arm": self.arm, "rmse": ms(self.rmse), "mae": ms(self.mae),
            "per_seed_rmse": [round(x, 3) for x in self.rmse], "train_rows": self.train_rows,
        }  # fmt: skip


def score_arms(
    rows: dict[str, list[dict[str, Any]]], config: ExperimentConfig
) -> tuple[dict[str, ArmScore], dict[str, Any]]:
    """Train one model per arm and seed; test every model on the clean test engines."""
    import numpy as np
    from sklearn.ensemble import HistGradientBoostingRegressor
    from sklearn.metrics import mean_absolute_error, mean_squared_error

    def matrix(data: list[dict[str, Any]]) -> tuple[Any, Any]:
        x = np.array([[np.nan if r[f] is None else float(r[f]) for f in FEATURES] for r in data], dtype=float)
        y = np.array([min(float(r["rul_cycles"]), config.rul_cap) for r in data], dtype=float)
        return x, y

    engines = sorted({r["engine_serial"] for r in rows["clean"]})
    scores = {arm: ArmScore(arm) for arm in rows}
    split: dict[str, Any] = {}
    for seed in config.model_seeds:
        test_engines = {e for e in engines if is_test(e, seed, config.test_share)}
        x_test, y_test = matrix([r for r in rows["clean"] if r["engine_serial"] in test_engines])
        split[str(seed)] = {"test_engines": len(test_engines), "test_rows": len(y_test)}
        for arm, data in rows.items():
            train = [r for r in data if r["engine_serial"] not in test_engines]
            x, y = matrix(train)
            model = HistGradientBoostingRegressor(max_iter=200, learning_rate=0.1, random_state=seed)
            model.fit(x, y)
            pred = model.predict(x_test)
            scores[arm].rmse.append(float(mean_squared_error(y_test, pred) ** 0.5))
            scores[arm].mae.append(float(mean_absolute_error(y_test, pred)))
            scores[arm].train_rows.append(len(y))
    return scores, split


def run(
    base: Settings, work: Path, config: ExperimentConfig, progress: Callable[[str], None] | None = None
) -> dict[str, Any]:
    say = progress or (lambda _m: None)
    started = time.perf_counter()
    specs = config.fault_specs()
    parsed = [faults.parse(f, config.start) for f in specs]
    arms = {arm: arm_settings(base, work, arm, config) for arm in ARMS}
    say(f"clean run: {config.days} days")
    run_pipeline(arms["clean"], [], config.days, config.start)
    if not gold.build(arms["clean"]).success:
        raise ExperimentError("gold did not build on clean data")
    say(f"faulted run with Pactline: {len(specs)} fault windows")
    run_pipeline(arms["with_pactline"], parsed, config.days, config.start)
    with_gold = gold.build(arms["with_pactline"])
    say("without Pactline: quarantined rows released to silver, gold rebuilt without tests")
    shutil.copytree(work / "with_pactline" / "warehouse", work / "without_pactline" / "warehouse")
    released = release_quarantine(arms["without_pactline"])
    without_gold = gold.run_models(arms["without_pactline"])
    rows = {arm: features(s) for arm, s in arms.items()}
    if not rows["clean"]:
        raise ExperimentError("no labelled rows: no engine removal in the window (use more days)")
    say("training and scoring")
    scores, split = score_arms(rows, config)
    by = {a: s.as_dict() for a, s in scores.items()}
    diffs = [
        w - p for w, p in zip(scores["without_pactline"].rmse, scores["with_pactline"].rmse, strict=True)
    ]
    return {
        "config": {**{k: v for k, v in config.__dict__.items() if k != "start"}, "start": config.start.isoformat(),
                   "fault_windows": {s.split("@")[0]: sum(1 for x in specs if x.startswith(s.split("@")[0]))
                                     for s in specs}},
        "quarantined_rows_released": released,
        "gold_with_pactline_success": with_gold.success,
        "gold_without_pactline_tests_run": False,
        "gold_without_pactline_models_success": without_gold.success,
        "labelled_rows": {a: len(r) for a, r in rows.items()},
        "split": split,
        "scores": by,
        "rmse_difference_without_minus_with": {"mean": round(statistics.fmean(diffs), 3),
                                               "per_seed": [round(d, 3) for d in diffs]},
        "duration_s": round(time.perf_counter() - started, 1),
    }  # fmt: skip


def report_markdown(result: dict[str, Any]) -> str:
    c = result["config"]
    s = result["scores"]
    lines = [
        f"{c['days']} simulated days (seed {c['sim_seed']}), fault windows {json.dumps(c['fault_windows'])}; "
        f"{len(c['model_seeds'])} model seeds; RUL capped at {c['rul_cap']}; test share {c['test_share']}.",
        f"Quarantined telemetry rows released in the no-enforcement arm: {result['quarantined_rows_released']}.",
        "",
        "| Arm | Test RMSE (mean ± sd) | Test MAE (mean ± sd) | Labelled rows |",
        "|---|---|---|---|",
    ]
    for arm in ARMS:
        a = s[arm]
        lines.append(f"| {arm.replace('_', ' ')} | {a['rmse']['mean']} ± {a['rmse']['std']} "
                     f"| {a['mae']['mean']} ± {a['mae']['std']} | {result['labelled_rows'][arm]} |")  # fmt: skip
    d = result["rmse_difference_without_minus_with"]
    lines += ["", f"RMSE without minus with Pactline: {d['mean']} (per seed: {', '.join(map(str, d['per_seed']))}).",
              f"Run time: {result['duration_s']} s."]  # fmt: skip
    return "\n".join(lines) + "\n"
