"""Alerts (FR-19): T-MON-009 (no webhook: logged and stored) and T-MON-010 (webhook on a local mock
server: sent, retried, rate-limited, never leaking the URL)."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from sqlalchemy import select

from pactline.config import Settings
from pactline.contracts.models import Severity
from pactline.engine.runner import RuleResult, RunCounts, RunResult
from pactline.store import alerts
from pactline.store.db import session
from pactline.store.models import Alert, Incident
from pactline.store.runs import record_run

FAILING = [RuleResult("t.v:range", "v", "range", Severity.ERROR, 2)]


def _result(rules: list[RuleResult] | None = None, batch: str = "B-01", obj: str = "t") -> RunResult:
    return RunResult(
        run_id="r1", contract_id="c", contract_version="1.0.0", object_name=obj, batch_id=batch,
        status="succeeded", counts=RunCounts(10, 8, 2, 0, 0), rule_results=FAILING if rules is None else rules,
    )  # fmt: skip


def _alerts() -> list[Alert]:
    with session() as s:
        return list(s.scalars(select(Alert).order_by(Alert.id)))


@dataclass
class Hook:
    url: str
    bodies: list[dict[str, Any]] = field(default_factory=list)
    statuses: list[int] = field(default_factory=list)  # responses to give, in order; then 200


@pytest.fixture
def hook() -> Iterator[Hook]:
    state = Hook(url="")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            state.bodies.append(json.loads(body))
            self.send_response(state.statuses.pop(0) if state.statuses else 200)
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    state.url = f"http://127.0.0.1:{server.server_address[1]}/hook/SECRET-TOKEN"  # gitleaks:allow
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield state
    server.shutdown()


# ---------------------------------------------------------------- T-MON-009: no webhook
def test_without_a_webhook_alerts_are_logged_and_stored(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="pactline.store.alerts")
    run = record_run(Settings(), _result(), "load")
    [a] = _alerts()
    assert (a.incident_id, a.channel, a.status, a.event_type, a.error) == (
        run.opened[0],
        "log",
        "logged",
        "opened",
        None,
    )
    assert a.created_at.tzinfo is not None and a.sent_at is None
    [rec] = [r for r in caplog.records if getattr(r, "event", None) == "alert"]
    assert rec.status == "logged" and rec.severity == "high"  # type: ignore[attr-defined]


def test_a_passing_run_sends_nothing() -> None:
    record_run(Settings(), _result(rules=[]), "load")
    assert _alerts() == []


def test_a_recurrence_inside_the_cooldown_is_suppressed() -> None:
    record_run(Settings(), _result(), "load")
    record_run(Settings(), _result(batch="B-02"), "load")
    first, second = _alerts()
    assert (first.status, second.status, second.event_type) == ("logged", "suppressed", "recurred")
    assert second.error is not None and "cooldown" in second.error


def test_without_a_cooldown_every_recurrence_alerts() -> None:
    settings = Settings(alert_cooldown_minutes=0)
    record_run(settings, _result(), "load")
    record_run(settings, _result(batch="B-02"), "load")
    assert [a.status for a in _alerts()] == ["logged", "logged"]


def test_the_hourly_limit_suppresses_a_flood() -> None:
    settings = Settings(alert_max_per_hour=3)
    for n in range(5):  # five different assets: five incidents
        record_run(settings, _result(obj=f"t{n}"), "load")
    assert [a.status for a in _alerts()] == ["logged"] * 3 + ["suppressed"] * 2
    assert "rate limit" in (_alerts()[-1].error or "")


# ---------------------------------------------------------------- T-MON-010: webhook
def test_webhook_sends_a_slack_message(hook: Hook) -> None:
    run = record_run(Settings(alert_webhook_url=hook.url), _result(), "load")
    [a] = _alerts()
    assert (a.channel, a.status, a.error) == ("slack", "sent", None) and a.sent_at is not None
    [body] = hook.bodies
    text = body["text"]
    assert text.startswith("[Pactline] HIGH incident #") and f"#{run.opened[0]} opened" in text
    assert "silver/t" in text and f"/incidents?id={run.opened[0]}" in text


def test_webhook_discord_format(hook: Hook) -> None:
    record_run(Settings(alert_webhook_url=hook.url, alert_webhook_format="discord"), _result(), "load")
    assert list(hook.bodies[0]) == ["content"] and _alerts()[0].channel == "discord"


def test_discord_is_detected_from_the_host() -> None:
    url = "https://discord.com/api/webhooks/1/x"  # gitleaks:allow
    assert alerts.channel_for(Settings(alert_webhook_url=url)) == "discord"
    assert alerts.channel_for(Settings(alert_webhook_url="https://hooks.slack.com/services/x")) == "slack"
    assert alerts.channel_for(Settings()) == "log"


def test_a_server_error_is_retried_once(hook: Hook) -> None:
    hook.statuses = [503]
    record_run(Settings(alert_webhook_url=hook.url), _result(), "load")
    assert len(hook.bodies) == 2 and _alerts()[0].status == "sent"


def test_a_failure_is_recorded_without_the_url(hook: Hook, caplog: pytest.LogCaptureFixture) -> None:
    hook.statuses = [500, 500]
    caplog.set_level(logging.DEBUG)
    run = record_run(Settings(alert_webhook_url=hook.url), _result(), "load")
    [a] = _alerts()
    assert (a.status, a.error) == ("failed", "HTTP 500") and run.status == "succeeded"
    assert "SECRET-TOKEN" not in caplog.text and "SECRET-TOKEN" not in repr(a.__dict__)


def test_a_client_error_is_not_retried(hook: Hook) -> None:
    hook.statuses = [404]
    record_run(Settings(alert_webhook_url=hook.url), _result(), "load")
    assert len(hook.bodies) == 1 and _alerts()[0].error == "HTTP 404"


def test_an_unreachable_webhook_fails_the_alert_not_the_run() -> None:
    run = record_run(Settings(alert_webhook_url="http://127.0.0.1:9/hook"), _result(), "load")
    assert run.status == "succeeded"
    [a] = _alerts()
    assert a.status == "failed" and a.error == "ConnectError"


@pytest.mark.parametrize(
    "url", ["http://hooks.example.com/x", "ftp://127.0.0.1/x", "file:///etc/passwd", "https:///nohost"]
)
def test_only_https_or_local_http_webhooks(url: str) -> None:
    record_run(Settings(alert_webhook_url=url), _result(), "load")
    [a] = _alerts()
    assert a.status == "failed" and (a.error or "").startswith("webhook URL refused")


def test_suppressed_alerts_are_not_sent(hook: Hook) -> None:
    settings = Settings(alert_webhook_url=hook.url)
    record_run(settings, _result(), "load")
    record_run(settings, _result(batch="B-02"), "load")
    assert len(hook.bodies) == 1 and [a.status for a in _alerts()] == ["sent", "suppressed"]


def test_a_store_error_while_alerting_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_: object) -> None:
        raise RuntimeError("store down")

    monkeypatch.setattr(alerts, "alert", boom)
    run = record_run(Settings(), _result(), "load")
    assert run.opened and alerts.notify(Settings(), run.id, run.opened) == []


def test_recurrence_message_counts_occurrences() -> None:
    settings = Settings(alert_cooldown_minutes=0)
    record_run(settings, _result(), "load")
    run = record_run(settings, _result(batch="B-02"), "load")
    with session() as s:
        incident = s.get(Incident, run.opened[0])
        assert incident is not None
        assert "seen again (2 times)" in alerts.message(incident, "recurred", settings)


def test_replay_runs_alert_too(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[int, list[int]]] = []
    monkeypatch.setattr(
        alerts, "notify", lambda settings, run_id, ids: calls.append((run_id, list(ids))) or []
    )
    record_run(Settings(), _result(), "load")
    assert calls and calls[0][1]
