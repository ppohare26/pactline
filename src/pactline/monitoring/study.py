"""False-positive study for anomaly detection (FR-16, T-MON-005).

Replays months of *clean* simulated telemetry through the same verdict the pipeline uses: each
hourly batch's metrics (`rows_distinct`, null rates, sensor means; `engine.profile`) are judged against
the previous `window` batches, in delivery order. Every flag on clean data is a false positive.
The metrics come straight from the simulator in one DuckDB query instead of thousands of
pipeline runs; the expressions are the engine's own (`profile_exprs`).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from pactline.contracts.models import SchemaObject
from pactline.engine.profile import profile_exprs
from pactline.monitoring.anomaly import judge
from pactline.sources.simulation import SimConfig, Simulation
from pactline.store.anomalies import AnomalyConfig

Series = Sequence[Mapping[str, float]]  # one mapping of metric -> value per batch, in order


@dataclass
class StudyResult:
    batches: int
    judged_batches: int  # batches with enough history to be judged
    judgements: int  # metric verdicts made
    flags: int
    flagged_batches: int
    by_metric: dict[str, int] = field(default_factory=dict)
    config: AnomalyConfig = field(default_factory=AnomalyConfig)

    @property
    def metric_fp_rate(self) -> float:
        """False positives per metric verdict."""
        return self.flags / self.judgements if self.judgements else 0.0

    @property
    def batch_fp_rate(self) -> float:
        """Share of judged batches with at least one false positive (what opens an incident)."""
        return self.flagged_batches / self.judged_batches if self.judged_batches else 0.0

    def as_dict(self) -> dict[str, Any]:
        c = self.config
        return {
            "k": c.k, "window": c.window, "min_history": c.min_history, "batches": self.batches,
            "judged_batches": self.judged_batches, "judgements": self.judgements, "flags": self.flags,
            "flagged_batches": self.flagged_batches, "metric_fp_rate": round(self.metric_fp_rate, 6),
            "batch_fp_rate": round(self.batch_fp_rate, 6),
            "by_metric": dict(sorted(self.by_metric.items(), key=lambda kv: (-kv[1], kv[0]))),
        }  # fmt: skip


def replay_series(series: Series, config: AnomalyConfig) -> StudyResult:
    """Judge every batch of `series` against the batches before it, as the pipeline would."""
    history: dict[str, list[float]] = {}
    by_metric: Counter[str] = Counter()
    judged_batches = judgements = flags = flagged_batches = 0
    for batch in series:
        judged_here = flagged_here = False
        for metric, value in batch.items():
            past = history.setdefault(metric, [])
            v = judge(metric, value, past[-config.window :], config.k, config.min_history)
            if v.judged:
                judged_here = True
                judgements += 1
                if v.anomalous:
                    flags += 1
                    flagged_here = True
                    by_metric[metric] += 1
            past.append(value)
        judged_batches += judged_here
        flagged_batches += flagged_here
    return StudyResult(
        len(series), judged_batches, judgements, flags, flagged_batches, dict(by_metric), config
    )


def clean_series(
    cmapss_dir: Path, obj: SchemaObject, start: date, days: int, seed: int
) -> list[dict[str, float]]:
    """Hourly metrics of clean simulated telemetry, in batch order (hours with no rows are not
    delivered, so they are not batches)."""
    sim = Simulation(
        cmapss_dir, SimConfig(seed=seed, start=start, days=days, late_rate=0.0, duplicate_batch_rate=0.0)
    )
    exprs = profile_exprs(obj)
    select = ", ".join(sql for _, sql in exprs)
    rows = sim.query(
        f"SELECT gateway_batch_id, count(*), {select} FROM ({sim.telemetry_sql(all_hours=True)}) "
        "GROUP BY gateway_batch_id ORDER BY gateway_batch_id"
    )
    out = []
    for row in rows:
        metrics = {"rows_distinct": float(row[1])}  # clean data has no duplicates  # type: ignore[arg-type]
        metrics.update({name: float(v) for (name, _), v in zip(exprs, row[2:], strict=True) if v is not None})  # type: ignore[arg-type]
        out.append(metrics)
    return out


def report_markdown(result: StudyResult, days: int, seed: int) -> str:
    d = result.as_dict()
    lines = [
        f"Clean simulated telemetry: {days} days (seed {seed}), {d['batches']} hourly batches, "
        f"k = {d['k']}, window = {d['window']}, minimum history = {d['min_history']}.",
        "",
        "| Measure | Value |",
        "|---|---|",
        f"| Batches judged | {d['judged_batches']} |",
        f"| Metric verdicts | {d['judgements']} |",
        f"| False positives (metric verdicts) | {d['flags']} ({d['metric_fp_rate']:.4%}) |",
        f"| Batches with at least one false positive | {d['flagged_batches']} ({d['batch_fp_rate']:.2%}) |",
        "",
        "| Metric | False positives |",
        "|---|---|",
        *[f"| `{m}` | {n} |" for m, n in d["by_metric"].items()],
    ]
    if not d["by_metric"]:
        lines.append("| (none) | 0 |")
    return "\n".join(lines) + "\n"
