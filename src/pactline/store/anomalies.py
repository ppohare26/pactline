"""Judge a load run's metrics against their history in the metadata store (FR-16).

Only `load` runs that delivered a batch the engine read feed or use a baseline: replays, gold
checks, empty hours (`no_delivery`) and blocked batches (already a critical incident; a type
change is blocked before any row is counted) measure something else. A check row (`check_kind = 'anomaly'`) is written
for each metric that is anomalous now, and for each metric with an open anomaly incident on the
asset (so the incident's timeline gets `passed_again` when the metric is back in range).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from pactline.monitoring.anomaly import Verdict, judge, watched
from pactline.monitoring.signals import IncidentCandidate
from pactline.store.models import CheckResult, Incident, MetricObservation, PipelineRun

RULE_PREFIX = "anomaly:"
SKIPPED = ("no_delivery", "blocked")
SEVERITY = "medium"  # incident severity; the check itself is a warning


@dataclass(frozen=True)
class AnomalyConfig:
    k: float = 3.5
    window: int = 168
    min_history: int = 14


def rule_key(metric: str) -> str:
    return f"{RULE_PREFIX}{metric}"


def history(s: Session, asset: str, metric: str, before_run: int, window: int) -> list[float]:
    """The last `window` values of `metric` on `asset` from earlier delivering load runs."""
    rows = s.scalars(
        select(MetricObservation.value)
        .join(PipelineRun, PipelineRun.id == MetricObservation.run_id)
        .where(
            MetricObservation.asset_key == asset,
            MetricObservation.metric == metric,
            MetricObservation.run_id != before_run,
            PipelineRun.kind == "load",
            PipelineRun.status.not_in(SKIPPED),
        )
        .order_by(MetricObservation.observed_at.desc(), MetricObservation.id.desc())
        .limit(window)
    ).all()
    return [float(v) for v in rows]


def open_anomaly_rules(s: Session, asset: str) -> set[str]:
    return set(
        s.scalars(
            select(Incident.rule_key).where(
                Incident.asset_key == asset,
                Incident.status != "resolved",
                Incident.rule_key.startswith(RULE_PREFIX),
            )
        ).all()
    )


def evaluate(
    s: Session,
    run: PipelineRun,
    asset: str,
    metrics: Iterable[tuple[str, float]],
    config: AnomalyConfig,
    at: datetime,
) -> tuple[list[CheckResult], list[IncidentCandidate], list[Verdict]]:
    """Judge every watched metric of `run`. Returns the check rows to store, the incident
    candidates (one per anomalous metric) and every verdict (for logs and tests)."""
    if run.kind != "load" or run.status in SKIPPED:
        return [], [], []
    still_open = open_anomaly_rules(s, asset)
    checks, candidates, verdicts = [], [], []
    for metric, value in metrics:
        if not watched(metric):
            continue
        v = judge(
            metric, value, history(s, asset, metric, run.id, config.window), config.k, config.min_history
        )
        verdicts.append(v)
        key = rule_key(metric)
        if not v.anomalous and key not in still_open:
            continue
        checks.append(
            CheckResult(
                check_kind="anomaly", check_key=key, severity="warning", passed=not v.anomalous if v.judged else None,
                observed=v.value, threshold={"lower": v.lower, "upper": v.upper, "median": v.median,
                                             "history": v.history, "k": v.k},
                detail=v.describe(), evaluated_at=at,
            )
        )  # fmt: skip
        if v.anomalous:
            candidates.append(
                IncidentCandidate(
                    asset, key, SEVERITY, run.partition_key, run.orchestrator_run_id, v.describe()
                )
            )
    return checks, candidates, verdicts
