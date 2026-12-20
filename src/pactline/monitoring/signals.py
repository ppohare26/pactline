"""Incident signals: which failures of a run open or update an incident (FR-17).

Each signal carries a stable fingerprint per (asset, rule), so a failure that repeats updates the
one open incident instead of opening another. `store.runs.record_run` turns signals into
incidents; `emit` also logs each one (`event=incident_candidate`).
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Sequence
from dataclasses import dataclass

from pactline.contracts.models import Severity
from pactline.engine.runner import RunResult
from pactline.monitoring.sla import SlaResult

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class IncidentCandidate:
    asset: str
    rule: str
    severity: str  # critical | high
    batch_id: str
    run_id: str
    detail: str

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(f"{self.asset}|{self.rule}".encode()).hexdigest()[:16]


def incident_candidates(
    result: RunResult, sla: Sequence[SlaResult] = (), asset: str | None = None
) -> list[IncidentCandidate]:
    """Failures that open or update an incident: a blocked batch or a reconciliation
    mismatch (critical); error-severity rows quarantined, error dataset checks and SLA breaches (high).
    `asset` defaults to the silver table the run wrote."""
    asset = asset or f"silver/{result.object_name}"
    out = []

    def add(rule: str, severity: str, detail: str) -> None:
        out.append(IncidentCandidate(asset, rule, severity, result.batch_id, result.run_id, detail))

    if result.status == "blocked":
        for s in result.schema_findings:
            if s.blocking:
                add(s.key, "critical", s.detail)
    if result.status != "blocked" and not result.counts.reconciled:
        add("reconciliation", "critical", "rows_in != valid + quarantined + deduplicated")
    for r in result.rule_results:
        if r.severity is Severity.ERROR and r.failed_rows:
            add(r.key, "high", f"{r.failed_rows} rows quarantined")
    for d in result.failed_dataset_errors:
        add(d.id, "high", f"observed {d.observed}, expected {d.threshold}")
    for v in sla:
        if v.breached and v.severity is Severity.ERROR and v.kind != "rowCount":  # volume = dataset rule
            add(
                v.id,
                "high",
                f"observed {v.observed} {v.unit or ''}, limit {v.threshold} {v.unit or ''}".strip(),
            )
    return out


def emit(candidates: Sequence[IncidentCandidate]) -> None:
    for c in candidates:
        log.warning(
            "incident candidate",
            extra={
                "event": "incident_candidate",
                "fingerprint": c.fingerprint,
                "asset": c.asset,
                "rule": c.rule,
                "severity": c.severity,
                "batch_id": c.batch_id,
                "detail": c.detail,
            },
        )
