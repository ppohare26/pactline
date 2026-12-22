"""The facts an incident summary may use (FR-20): structured metadata only, never data rows.

`incident_facts` reads the metadata store only (the warehouse, where the rows are, is never
opened): the incident, counts of its timeline events, its most recent failing checks with their
run's counts, and its blast radius. `flatten` turns the nested facts into `path: value` pairs such
as `checks[0].failed_rows: 44`; a summary claim must cite these paths (`ai.grounding`).
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterator, Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from pactline.store import lineage
from pactline.store.models import CheckResult, Incident, IncidentEvent, PipelineRun

MAX_CHECKS = 3
MAX_ASSETS = 8
Facts = dict[str, Any]


def _when(value: datetime | None) -> str | None:
    return value.strftime("%Y-%m-%d %H:%M UTC") if value else None


def _check(check: CheckResult, run: PipelineRun | None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "kind": check.check_kind, "key": check.check_key, "severity": check.severity,
        "passed": check.passed, "failed_rows": check.failed_rows, "observed": check.observed,
        "threshold": check.threshold, "detail": check.detail, "evaluated_at": _when(check.evaluated_at),
    }  # fmt: skip
    if run is not None:
        out["run"] = {
            "batch_id": run.partition_key, "status": run.status, "rows_in": run.rows_in,
            "rows_valid": run.rows_valid, "rows_quarantined": run.rows_quarantined,
            "rows_deduplicated": run.rows_deduplicated,
        }  # fmt: skip
    return {k: v for k, v in out.items() if v is not None}


def incident_facts(s: Session, incident: Incident) -> Facts:
    events = s.scalars(
        select(IncidentEvent).where(IncidentEvent.incident_id == incident.id).order_by(IncidentEvent.id)
    ).all()
    counts = Counter(e.event_type for e in events)
    raised = [e for e in reversed(events) if e.event_type in ("opened", "recurred")]
    check_ids = [e.check_result_id for e in raised if e.check_result_id]
    checks = []
    for cid in dict.fromkeys(check_ids):  # newest first, each once
        check = s.get(CheckResult, cid)
        if check is not None:
            checks.append(_check(check, s.get(PipelineRun, check.run_id)))
        if len(checks) == MAX_CHECKS:
            break
    downstream = [a for a, _ in lineage.walk(s, incident.asset_key, "downstream")]
    last = events[-1] if events else None
    facts: Facts = {
        "incident": {
            "id": incident.id, "title": incident.title, "asset": incident.asset_key, "rule": incident.rule_key,
            "severity": incident.severity, "status": incident.status, "opened_at": _when(incident.opened_at),
            "last_seen_at": _when(incident.last_seen_at), "occurrences": incident.occurrences,
            "acknowledged_at": _when(incident.acknowledged_at), "resolved_at": _when(incident.resolved_at),
            "root_cause": incident.root_cause,
        },
        "timeline": {
            **{f"{kind}_events": n for kind, n in sorted(counts.items())},
            "last_event": last.event_type if last else None,
            "last_event_at": _when(last.at) if last else None,
        },
        "checks": checks,
        "blast_radius": {"count": len(downstream), "assets": downstream[:MAX_ASSETS]},
    }  # fmt: skip
    facts["incident"] = {k: v for k, v in facts["incident"].items() if v is not None}
    facts["timeline"] = {k: v for k, v in facts["timeline"].items() if v is not None}
    return facts


def flatten(value: Any, prefix: str = "") -> Iterator[tuple[str, Any]]:
    """Leaf values by path: `incident.rule`, `checks[0].run.rows_in`, `blast_radius.assets[1]`."""
    if isinstance(value, Mapping):
        for k, v in value.items():
            yield from flatten(v, f"{prefix}.{k}" if prefix else str(k))
    elif isinstance(value, list | tuple):
        for i, v in enumerate(value):
            yield from flatten(v, f"{prefix}[{i}]")
    else:
        if isinstance(value, float) and not math.isfinite(value):
            value = str(value)
        yield prefix, value


def flat(facts: Facts) -> dict[str, Any]:
    return dict(flatten(facts))
