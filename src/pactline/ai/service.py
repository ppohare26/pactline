"""Summaries for stored incidents: the one shown, and generating a new one (FR-20).

* `current` is what the API and UI show: the stored model summary, flagged `stale` when the
  incident changed after it was written; otherwise a template built from the facts right now,
  so every incident always has a summary (T-AI-004).
* `generate` asks the model. A grounded result is stored on the incident (`ai_summary`,
  `ai_model`, `ai_generated_at`); a fallback is returned, not stored, so it never replaces an
  earlier model summary.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from pactline.ai.facts import flat, incident_facts
from pactline.ai.summary import Chat, summarize, template_summary
from pactline.config import Settings
from pactline.store.db import session
from pactline.store.models import Incident


def _changed_after(incident: Incident, at: datetime) -> bool:
    times = [
        t for t in (incident.last_seen_at, incident.acknowledged_at, incident.resolved_at) if t is not None
    ]
    return any(t > at for t in times)


def current(s: Session, incident: Incident) -> dict[str, Any]:
    stored = incident.ai_summary
    if stored and incident.ai_generated_at is not None:
        return {**stored, "stale": _changed_after(incident, incident.ai_generated_at)}
    facts = incident_facts(s, incident)
    return {**template_summary(facts).as_json(flat(facts)), "stale": False}


class IncidentNotFoundError(LookupError):
    pass


def generate(settings: Settings, incident_id: int, chat: Chat | None, model: str | None) -> dict[str, Any]:
    """Read the facts, close the session, ask the model (seconds to minutes), then store a
    grounded result in a new short transaction."""
    with session(settings) as s:
        incident = s.get(Incident, incident_id)
        if incident is None:
            raise IncidentNotFoundError(f"incident {incident_id} not found")
        facts = incident_facts(s, incident)
    summary = summarize(facts, chat, model)
    out = summary.as_json(flat(facts))
    if summary.source == "model":
        with session(settings) as s:
            incident = s.get(Incident, incident_id)
            if incident is not None:
                incident.ai_summary, incident.ai_model = out, summary.model
                incident.ai_generated_at = summary.generated_at
    return {**out, "stale": False}
