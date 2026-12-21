"""Incident summaries through the API (FR-20; T-AI-002, T-AI-004)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pactline.ai import ollama
from pactline.api.app import create_app
from pactline.config import Environment, Settings
from pactline.contracts.models import Severity
from pactline.engine.runner import RuleResult, RunCounts, RunResult
from pactline.store.db import session
from pactline.store.models import Incident
from pactline.store.runs import record_run
from tests.unit.api.conftest import KEY, WRITE


def _incident(settings: Settings, batch: str = "B-01") -> int:
    rules = [RuleResult("t.v:range", "v", "range", Severity.ERROR, 3)]
    result = RunResult(
        "r", "c", "1.0.0", "t", batch, "succeeded", RunCounts(10, 7, 3, 0, 0), rule_results=rules
    )
    return record_run(settings, result, "load").opened[0]


def _fake(reply: dict[str, Any]) -> Any:
    def chat(messages: list[dict[str, str]], schema: dict[str, Any]) -> str:
        return json.dumps(reply)

    return chat


GOOD = {
    "claims": [
        {"text": "t.v:range failed on silver/t for 3 of 10 rows in batch B-01.",
         "cites": ["incident.rule", "incident.asset", "checks[0].failed_rows", "checks[0].run.rows_in",
                   "checks[0].run.batch_id"]},
        {"text": "It was resolved yesterday.", "cites": ["incident.status"]},  # dropped: not grounded
    ]
}  # fmt: skip


def test_every_incident_has_a_summary_without_a_model(client: TestClient, settings: Settings) -> None:
    """T-AI-004: with no model summary stored, the API serves the template, built now."""
    iid = _incident(settings)
    body = client.get(f"/api/v1/incidents/{iid}").json()["summary"]
    assert body["source"] == "template" and body["stale"] is False and body["model"] is None
    assert body["claims"][0]["text"] == "t.v:range failed on silver/t (severity high, status open)."
    assert {"field": "incident.status", "value": "open"} in body["claims"][0]["cites"]


def test_generating_needs_the_api_key(client: TestClient, settings: Settings) -> None:
    iid = _incident(settings)
    assert client.post(f"/api/v1/incidents/{iid}/summary").status_code == 401
    assert client.post("/api/v1/incidents/999/summary", headers=WRITE).status_code == 404


def test_an_unreachable_model_returns_the_template_and_stores_nothing(
    client: TestClient, settings: Settings
) -> None:
    """T-AI-004: tests point Ollama at a closed port."""
    iid = _incident(settings)
    r = client.post(f"/api/v1/incidents/{iid}/summary", headers=WRITE)
    assert r.status_code == 200
    body = r.json()
    assert body["source"] == "template" and body["fallback_reason"].startswith(
        "model unavailable: ConnectError"
    )
    with session(settings) as s:
        incident = s.get(Incident, iid)
        assert incident is not None and incident.ai_summary is None


def test_a_grounded_model_summary_is_stored_and_served(
    client: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T-AI-002: only grounded claims are kept; the summary is stored and goes stale on change."""
    iid = _incident(settings)
    monkeypatch.setattr(ollama, "from_settings", lambda s, model=None: _fake(GOOD))
    body = client.post(f"/api/v1/incidents/{iid}/summary", headers=WRITE).json()
    assert body["source"] == "model" and body["model"] == settings.ai_model and body["dropped_claims"] == 1
    assert [c["text"] for c in body["claims"]] == [GOOD["claims"][0]["text"]]
    assert body["claims"][0]["cites"][2] == {"field": "checks[0].failed_rows", "value": 3}
    with session(settings) as s:
        incident = s.get(Incident, iid)
        assert incident is not None and incident.ai_model == settings.ai_model and incident.ai_generated_at
    shown = client.get(f"/api/v1/incidents/{iid}").json()["summary"]
    assert shown["source"] == "model" and shown["stale"] is False

    assert _incident(settings, "B-02") == iid  # the same rule fails again: the incident recurs
    assert client.get(f"/api/v1/incidents/{iid}").json()["summary"]["stale"] is True


def test_a_failed_model_reply_does_not_replace_a_stored_summary(
    client: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    iid = _incident(settings)
    monkeypatch.setattr(ollama, "from_settings", lambda s, model=None: _fake(GOOD))
    client.post(f"/api/v1/incidents/{iid}/summary", headers=WRITE)
    monkeypatch.setattr(ollama, "from_settings", lambda s, model=None: _fake({"claims": "nope"}))
    body = client.post(f"/api/v1/incidents/{iid}/summary", headers=WRITE).json()
    assert body["source"] == "template" and body["fallback_reason"].startswith("invalid model output")
    assert client.get(f"/api/v1/incidents/{iid}").json()["summary"]["source"] == "model"


def test_generating_is_off_in_demo_mode(tmp_path: Path) -> None:
    demo = Settings(api_key=KEY, env=Environment.DEMO, warehouse_path=tmp_path / "wh.duckdb")  # type: ignore[arg-type]
    iid = _incident(demo)
    with TestClient(create_app(demo), raise_server_exceptions=False) as c:
        r = c.post(f"/api/v1/incidents/{iid}/summary", headers=WRITE)
    assert r.status_code == 403 and "demo mode" in r.json()["error"]["message"]


def test_ai_can_be_turned_off() -> None:
    assert ollama.from_settings(Settings(ai_enabled=False)) is None
    assert ollama.from_settings(Settings(ai_model="")) is None
    chat = ollama.from_settings(Settings(), model="phi4-mini")
    assert chat is not None and chat.model == "phi4-mini" and chat.keep_alive == "0s"
