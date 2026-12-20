"""Incident lifecycle (FR-17): open, deduplicate, acknowledge, resolve.

* One incident is open per fingerprint (asset and rule); a repeat failure updates it
  (`recurred`) and the database enforces the rule with a partial unique index.
* A later run where the rule passes adds `passed_again` to the timeline, nothing more.
* A replay that leaves no quarantined row failing the rule resolves it (`auto_resolved`).
* Otherwise a person resolves it, optionally with a root cause:
  open -> acknowledged -> resolved, or open -> resolved. Nothing else is allowed.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from pactline.monitoring.signals import IncidentCandidate
from pactline.store.models import Incident, IncidentEvent

SEVERITY_RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}
TRANSITIONS = {("open", "acknowledged"), ("open", "resolved"), ("acknowledged", "resolved")}


class IncidentError(ValueError):
    """An incident that does not exist or a change its state does not allow."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code  # not_found | invalid_transition


def now() -> datetime:
    return datetime.now(UTC)


def open_incident(s: Session, fingerprint: str) -> Incident | None:
    return s.scalar(
        select(Incident).where(Incident.fingerprint == fingerprint, Incident.status != "resolved")
    )


def _event(
    s: Session,
    incident: Incident,
    kind: str,
    at: datetime,
    *,
    run_id: int | None = None,
    check_result_id: int | None = None,
    actor: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    s.add(
        IncidentEvent(
            incident_id=incident.id, event_type=kind, run_id=run_id, check_result_id=check_result_id,
            actor=actor, at=at, detail=detail,
        )
    )  # fmt: skip


def raise_incidents(
    s: Session,
    candidates: Iterable[IncidentCandidate],
    run_id: int | None,
    check_ids: dict[str, int] | None = None,
) -> list[Incident]:
    """Open an incident per new fingerprint, or record a recurrence on the open one."""
    at, out = now(), []
    check_ids = check_ids or {}
    seen: set[str] = set()
    for c in candidates:
        if c.fingerprint in seen:  # the same rule twice in one run: one event
            continue
        seen.add(c.fingerprint)
        detail = {"batch_id": c.batch_id, "engine_run_id": c.run_id, "detail": c.detail}
        incident = open_incident(s, c.fingerprint)
        if incident is None:
            incident = Incident(
                fingerprint=c.fingerprint, asset_key=c.asset, rule_key=c.rule, title=f"{c.rule} failed on {c.asset}",
                severity=c.severity, status="open", opened_at=at, last_seen_at=at, occurrences=1,
            )  # fmt: skip
            s.add(incident)
            s.flush()
            kind = "opened"
        else:
            incident.occurrences += 1
            incident.last_seen_at = at
            if SEVERITY_RANK[c.severity] > SEVERITY_RANK[incident.severity]:
                incident.severity = c.severity
            kind = "recurred"
        _event(s, incident, kind, at, run_id=run_id, check_result_id=check_ids.get(c.rule), detail=detail)
        out.append(incident)
    return out


def note_passes(
    s: Session, asset: str, passed: dict[str, int], failing: set[str], run_id: int | None
) -> list[Incident]:
    """Add `passed_again` to open incidents on `asset` whose rule passed in this run.
    `passed` maps rule key to its check_result id; `failing` are rules that raised this run."""
    if not passed:
        return []
    at, out = now(), []
    rows = s.scalars(
        select(Incident).where(
            Incident.asset_key == asset, Incident.status != "resolved", Incident.rule_key.in_(list(passed))
        )
    ).all()
    for incident in rows:
        if incident.rule_key in failing:
            continue
        _event(s, incident, "passed_again", at, run_id=run_id, check_result_id=passed[incident.rule_key])
        out.append(incident)
    return out


def auto_resolve(
    s: Session, asset: str, rules: Iterable[str], open_rows: Callable[[str], int], run_id: int | None
) -> list[Incident]:
    """After a replay: resolve open incidents on `asset` for `rules` that no quarantined row
    still fails (`open_rows(rule)` counts them in the warehouse)."""
    rules = list(rules)
    if not rules:
        return []
    at, out = now(), []
    rows = s.scalars(
        select(Incident).where(
            Incident.asset_key == asset, Incident.status != "resolved", Incident.rule_key.in_(rules)
        )
    ).all()
    for incident in rows:
        if open_rows(incident.rule_key):
            continue
        incident.status, incident.resolved_at = "resolved", at
        _event(s, incident, "auto_resolved", at, run_id=run_id,
               detail={"reason": "replay left no quarantined row failing the rule"})  # fmt: skip
        out.append(incident)
    return out


def get(s: Session, incident_id: int) -> Incident:
    incident = s.get(Incident, incident_id)
    if incident is None:
        raise IncidentError(f"incident {incident_id} not found", "not_found")
    return incident


def change(
    s: Session,
    incident_id: int,
    status: str | None = None,
    root_cause: str | None = None,
    actor: str | None = None,
) -> Incident:
    """Acknowledge or resolve an incident and/or record its root cause."""
    incident = get(s, incident_id)
    at = now()
    if status is not None and status != incident.status:
        if (incident.status, status) not in TRANSITIONS:
            raise IncidentError(
                f"incident {incident_id} is {incident.status}; it cannot become {status}",
                "invalid_transition",
            )
        incident.status = status
        if status == "acknowledged":
            incident.acknowledged_at = at
        else:
            incident.resolved_at = at
        _event(
            s, incident, status, at, actor=actor, detail={"root_cause": root_cause} if root_cause else None
        )
    elif status is not None:
        raise IncidentError(f"incident {incident_id} is already {status}", "invalid_transition")
    if root_cause is not None:
        incident.root_cause = root_cause
        if status is None:
            _event(s, incident, "note", at, actor=actor, detail={"root_cause": root_cause})
    return incident
