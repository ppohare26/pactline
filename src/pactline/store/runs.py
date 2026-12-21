"""Record engine runs in the metadata store (FR-10, FR-17, FR-22).

`record_run` writes, in one transaction: the run with its reconciliation counts, one check result
per schema finding, row rule, dataset rule, SLA and the reconciliation itself, the run's metrics
(for anomaly baselines), the quarantined batch, and the incidents its failures open or update.
Every engine path ends here: pipeline loads, replays, gold contract checks and `pactline check`.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from pactline import __version__
from pactline.config import Settings
from pactline.engine.runner import RunResult
from pactline.monitoring import signals
from pactline.monitoring.signals import IncidentCandidate
from pactline.monitoring.sla import SlaResult
from pactline.store import alerts, anomalies, incidents
from pactline.store.anomalies import AnomalyConfig
from pactline.store.db import session
from pactline.store.models import (
    CheckResult,
    Contract,
    ContractRule,
    MetricObservation,
    PipelineRun,
    QuarantineBatch,
)

RECONCILIATION = "reconciliation"
# Kinds whose quarantined rows stay in the warehouse (a gold check copies gold out and back).
QUARANTINES = {"load", "replay", "check"}


@dataclass
class RecordedRun:
    id: int
    status: str
    opened: list[int] = field(default_factory=list)  # incident ids opened or updated
    passed_again: list[int] = field(default_factory=list)


def stored_status(result: RunResult) -> str:
    """A run whose counts do not add up is never `succeeded` (the database refuses it)."""
    if result.status == "succeeded" and not result.counts.reconciled:
        return "failed"
    return result.status


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) else None


def _json(value: Any) -> Any:
    if value is None or isinstance(value, bool | int | float | str):
        return value if not isinstance(value, float) or math.isfinite(value) else str(value)
    if isinstance(value, dict):
        return {str(k): _json(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_json(v) for v in value]
    return str(value)


def _checks(result: RunResult, sla: Sequence[SlaResult], at: datetime) -> Iterator[CheckResult]:
    def row(kind: str, key: str, severity: str, passed: bool | None, failed: int | None = None,
            observed: Any = None, threshold: Any = None, detail: str | None = None) -> CheckResult:  # fmt: skip
        return CheckResult(
            check_kind=kind, check_key=key, severity=severity, passed=passed, failed_rows=failed,
            observed=_json(observed), threshold=_json(threshold), detail=detail or None, evaluated_at=at,
        )  # fmt: skip

    for f in result.schema_findings:
        yield row("schema", f.key, "error" if f.blocking else "warning", not f.blocking, detail=f.detail)
    for r in result.rule_results:
        passed = None if r.note and not r.failed_rows else r.failed_rows == 0
        yield row("rule", r.key, r.severity.value, passed, r.failed_rows, detail=r.note)
    for d in result.dataset_results:
        yield row("dataset", d.id, d.severity.value, d.passed, None, d.observed, d.threshold, d.detail)
    for v in sla:
        yield row("sla", v.id, v.severity.value, v.passed, None, v.observed, v.threshold, v.detail)
    if result.status not in {"blocked", "no_delivery"}:
        c = result.counts
        yield row(
            RECONCILIATION, RECONCILIATION, "error", c.reconciled,
            observed={"rows_in": c.rows_in, "rows_valid": c.rows_valid, "rows_quarantined": c.rows_quarantined,
                      "rows_deduplicated": c.rows_deduplicated, "rows_warned": c.rows_warned},
            threshold="rows_in = rows_valid + rows_quarantined + rows_deduplicated",
        )  # fmt: skip


def _metrics(result: RunResult, sla: Sequence[SlaResult]) -> Iterator[tuple[str, float]]:
    c = result.counts
    yield "rows_in", c.rows_in
    yield "rows_valid", c.rows_valid
    yield "rows_quarantined", c.rows_quarantined
    yield "rows_deduplicated", c.rows_deduplicated
    yield "rows_warned", c.rows_warned
    yield (
        "rows_distinct",
        c.rows_in - c.rows_deduplicated,
    )  # volume for anomalies: a redelivery is not more data
    if c.rows_in:
        yield "quarantine_rate", c.rows_quarantined / c.rows_in
    yield "duration_s", round(result.duration_s, 4)
    for d in result.dataset_results:
        if (v := _number(d.observed)) is not None:
            yield f"dataset:{d.id}", v
    for s in sla:
        if (v := _number(s.observed)) is not None:
            yield f"sla:{s.id}", v
    yield from result.profile.items()


def _quarantine(s: Session, run: PipelineRun, kind: str, result: RunResult, at: datetime) -> None:
    if kind not in QUARANTINES or result.status in {"blocked", "no_delivery"}:
        return
    batch = s.scalar(
        select(QuarantineBatch).where(
            QuarantineBatch.table_ref == result.object_name, QuarantineBatch.batch_id == result.batch_id
        )
    )
    quarantined = result.counts.rows_quarantined
    if batch is None:
        if not quarantined:
            return
        batch = QuarantineBatch(table_ref=result.object_name, batch_id=result.batch_id, run_id=run.id)
        s.add(batch)
    if kind == "replay":
        batch.replay_run_id = run.id
        batch.status = "open" if quarantined else "replayed"
    else:  # a (re)load replaces the batch's quarantined rows
        batch.run_id = run.id
        batch.status = "open" if quarantined else "cleared"
    batch.row_count = quarantined
    batch.updated_at = at


def mark_discarded(s: Session, table: str, batch_id: str) -> None:
    """The batch's open rows were discarded in the warehouse."""
    batch = s.scalar(
        select(QuarantineBatch).where(
            QuarantineBatch.table_ref == table, QuarantineBatch.batch_id == batch_id
        )
    )
    if batch is not None:
        batch.status, batch.row_count, batch.updated_at = "discarded", 0, datetime.now(UTC)


def record(
    s: Session,
    result: RunResult,
    kind: str,
    sla: Sequence[SlaResult] = (),
    *,
    asset: str | None = None,
    extra: Sequence[IncidentCandidate] = (),
    anomaly: AnomalyConfig | None = None,
) -> RecordedRun:
    """Write the run in an open session (see `record_run`). With `anomaly`, a load run's metrics
    are also judged against their history (FR-16)."""
    asset = asset or f"silver/{result.object_name}"
    at = datetime.now(UTC)
    c = result.counts
    contract = s.scalar(
        select(Contract).where(
            Contract.odcs_id == result.contract_id, Contract.version == result.contract_version
        )
    )
    run = PipelineRun(
        orchestrator_run_id=result.run_id, kind=kind, asset_key=asset, object_name=result.object_name,
        partition_key=result.batch_id, status=stored_status(result),
        started_at=at - timedelta(seconds=result.duration_s), ended_at=at, rows_in=c.rows_in,
        rows_valid=c.rows_valid, rows_quarantined=c.rows_quarantined, rows_deduplicated=c.rows_deduplicated,
        rows_warned=c.rows_warned, duration_s=round(result.duration_s, 4), code_version=__version__,
        contract_odcs_id=result.contract_id, contract_version=result.contract_version,
        contract_id=contract.id if contract else None,
    )  # fmt: skip
    s.add(run)
    s.flush()
    rule_ids: dict[str, int] = {}
    if contract is not None:
        rule_ids = dict(
            s.execute(
                select(ContractRule.rule_key, ContractRule.id).where(ContractRule.contract_id == contract.id)
            ).all()
        )
    checks = list(_checks(result, sla, at))
    for check in checks:
        check.run_id = run.id
        check.rule_id = rule_ids.get(check.check_key)
    s.add_all(checks)
    metrics = list(_metrics(result, sla))
    s.add_all(MetricObservation(asset_key=asset, metric=m, value=float(v), run_id=run.id, observed_at=at)
              for m, v in metrics)  # fmt: skip
    found: list[IncidentCandidate] = []
    if anomaly is not None:
        anomaly_checks, found, _ = anomalies.evaluate(s, run, asset, metrics, anomaly, at)
        for check in anomaly_checks:
            check.run_id = run.id
        s.add_all(anomaly_checks)
        checks += anomaly_checks
    _quarantine(s, run, kind, result, at)
    s.flush()

    candidates = [*signals.incident_candidates(result, sla, asset=asset), *extra, *found]
    signals.emit(candidates)
    check_ids = {ch.check_key: ch.id for ch in checks}
    raised = incidents.raise_incidents(s, candidates, run.id, check_ids)
    passed = {ch.check_key: ch.id for ch in checks if ch.passed}
    again = incidents.note_passes(s, asset, passed, {c.rule for c in candidates}, run.id)
    return RecordedRun(run.id, run.status, [i.id for i in raised], [i.id for i in again])


def anomaly_config(settings: Settings) -> AnomalyConfig | None:
    if not settings.anomaly_enabled:
        return None
    return AnomalyConfig(settings.anomaly_k, settings.anomaly_window, settings.anomaly_min_history)


def record_run(
    settings: Settings,
    result: RunResult,
    kind: str,
    sla: Sequence[SlaResult] = (),
    *,
    asset: str | None = None,
    extra: Sequence[IncidentCandidate] = (),
) -> RecordedRun:
    """Record one engine run and everything it found, in one transaction on the store, then
    alert on the incidents it opened or updated (after the commit; FR-19)."""
    with session(settings) as s:
        recorded = record(s, result, kind, sla, asset=asset, extra=extra, anomaly=anomaly_config(settings))
    alerts.notify(settings, recorded.id, recorded.opened)
    return recorded
