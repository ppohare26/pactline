"""Alerts (Stage 8, FR-19): one notification per incident event, rate-limited.

After a run is recorded, every incident it opened or updated gets an alert:

* **no webhook** (`PACTLINE_ALERT_WEBHOOK_URL` unset): the alert is logged (`event=alert`) and
  stored with status `logged`; the UI shows it on the incident;
* **webhook**: it is posted as a Slack (`{"text"}`) or Discord (`{"content"}`) message, with a
  5 s timeout and one retry, and stored as `sent` or `failed` (with the HTTP status or error
  class, never the URL, which carries the channel's token);
* **rate limit**: at most one alert per incident every `alert_cooldown_minutes` (default 30)
  and `alert_max_per_hour` (default 20) in all; anything over is stored as `suppressed`.

Only `https://` webhooks are accepted (`http://` only to the local machine, for tests). Sending
never fails a run: any error is logged and recorded.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pactline.config import Settings
from pactline.store.db import session
from pactline.store.models import Alert, Incident, IncidentEvent

log = logging.getLogger(__name__)
# httpx logs every request URL at INFO, and a webhook URL carries the channel's token: whoever
# configures the root logger (uvicorn, Dagster, Streamlit) must not see it. Found in Stage 8 QA.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.INFO)

TIMEOUT_S = 5.0
ATTEMPTS = 2  # one retry
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
ALERTED_EVENTS = ("opened", "recurred")
DELIVERED = ("logged", "sent")  # what counts against the rate limit


class WebhookRefusedError(ValueError):
    """A webhook URL Pactline will not post to."""


@dataclass(frozen=True)
class Outcome:
    incident_id: int
    status: str
    channel: str
    error: str | None = None


def channel_for(settings: Settings) -> str:
    if settings.alert_webhook_url is None:
        return "log"
    if settings.alert_webhook_format != "auto":
        return settings.alert_webhook_format
    host = urlsplit(settings.alert_webhook_url.get_secret_value()).hostname or ""
    return "discord" if host.endswith(("discord.com", "discordapp.com")) else "slack"


def check_url(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme == "https" and parts.hostname:
        return
    if parts.scheme == "http" and parts.hostname in LOCAL_HOSTS:
        return
    raise WebhookRefusedError("webhook URL refused: use https:// (http:// only to this machine)")


def message(incident: Incident, event: str, settings: Settings) -> str:
    verb = "opened" if event == "opened" else f"seen again ({incident.occurrences} times)"
    return (
        f"[Pactline] {incident.severity.upper()} incident #{incident.id} {verb}: {incident.title}. "
        f"Asset {incident.asset_key}. {settings.ui_url.rstrip('/')}/incidents?id={incident.id}"
    )


def payload(channel: str, text: str) -> dict[str, str]:
    return {"content": text} if channel == "discord" else {"text": text}


def post(url: str, body: dict[str, str]) -> str | None:
    """POST the message; None when delivered, else a short reason (no URL in it)."""
    check_url(url)
    reason = "not sent"
    for _ in range(ATTEMPTS):
        try:
            resp = httpx.post(url, json=body, timeout=TIMEOUT_S, follow_redirects=False)
        except httpx.HTTPError as exc:
            reason = type(exc).__name__
            continue
        if resp.is_success:
            return None
        reason = f"HTTP {resp.status_code}"
        if resp.status_code < 500 and resp.status_code != 429:
            break  # a client error will not change on retry
    return reason


def _limited(s: Session, incident_id: int, settings: Settings, now: datetime) -> str | None:
    cooldown = now - timedelta(minutes=settings.alert_cooldown_minutes)
    if settings.alert_cooldown_minutes and s.scalar(
        select(func.count()).where(
            Alert.incident_id == incident_id, Alert.status.in_(DELIVERED), Alert.created_at > cooldown
        )
    ):
        return f"cooldown: an alert for this incident in the last {settings.alert_cooldown_minutes} min"
    hourly = s.scalar(
        select(func.count()).where(Alert.status.in_(DELIVERED), Alert.created_at > now - timedelta(hours=1))
    )
    if (hourly or 0) >= settings.alert_max_per_hour:
        return f"rate limit: {settings.alert_max_per_hour} alerts in the last hour"
    return None


def alert(s: Session, incident: Incident, event: str, settings: Settings) -> Outcome:
    """Decide, send and record one alert in an open session."""
    now = datetime.now(UTC)
    channel = channel_for(settings)
    status, error, sent_at = "logged", None, None
    limited = _limited(s, incident.id, settings, now)
    if limited:
        status, error = "suppressed", limited
    elif settings.alert_webhook_url is not None:
        try:
            reason = post(
                settings.alert_webhook_url.get_secret_value(),
                payload(channel, message(incident, event, settings)),
            )
        except WebhookRefusedError as exc:
            reason = str(exc)
        status, error, sent_at = (
            ("sent", None, datetime.now(UTC)) if reason is None else ("failed", reason, None)
        )
    s.add(
        Alert(incident_id=incident.id, channel=channel, status=status, event_type=event, created_at=now,
              sent_at=sent_at, error=error)
    )  # fmt: skip
    s.flush()
    log.warning(
        "alert",
        extra={"event": "alert", "incident_id": incident.id, "incident_event": event, "severity": incident.severity,
               "status": status, "channel": channel, "title": incident.title, "error": error},
    )  # fmt: skip
    return Outcome(incident.id, status, channel, error)


def notify(settings: Settings, run_id: int, incident_ids: Iterable[int]) -> list[Outcome]:
    """Alert on the incidents a recorded run opened or updated. Never raises."""
    ids = sorted(set(incident_ids))
    if not ids:
        return []
    try:
        with session(settings) as s:
            events = s.execute(
                select(IncidentEvent.incident_id, IncidentEvent.event_type).where(
                    IncidentEvent.run_id == run_id,
                    IncidentEvent.incident_id.in_(ids),
                    IncidentEvent.event_type.in_(ALERTED_EVENTS),
                )
            ).all()
            kind: dict[int, str] = {row[0]: row[1] for row in events}
            out = []
            for incident in s.scalars(
                select(Incident).where(Incident.id.in_(list(kind))).order_by(Incident.id)
            ):
                out.append(alert(s, incident, kind[incident.id], settings))
            return out
    except Exception:  # an alert must never fail the run that raised it
        log.exception("alerting failed", extra={"event": "alert_error", "run_id": run_id})
        return []
