"""Scoring summary models on the labelled set (FR-20, T-AI-003). Uses fake models."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from pactline.ai import ollama
from pactline.ai.evaluation import Item, evaluate, load_set, recall, report_markdown, template_score
from pactline.ai.facts import flat
from pactline.ai.summary import ModelError, template_summary
from pactline.cli import app

ROOT = Path(__file__).resolve().parents[3]
SET = ROOT / "evaluation" / "ai" / "incidents.json"
FACTS: dict[str, Any] = {
    "incident": {"id": 1, "title": "r failed on silver/t", "asset": "silver/t", "rule": "r", "severity": "high",
                 "status": "open", "opened_at": "2026-01-02 11:00 UTC", "last_seen_at": "2026-01-02 11:00 UTC",
                 "occurrences": 1},
    "timeline": {"opened_events": 1},
    "checks": [{"key": "r", "failed_rows": 4, "run": {"batch_id": "B", "rows_in": 9}}],
    "blast_radius": {"count": 0, "assets": []},
}  # fmt: skip
ITEM = Item("E01", "x", FACTS, ("incident.rule", "incident.asset", "checks[0].failed_rows"))


def _chat(reply: str | Exception) -> Any:
    def chat(messages: list[dict[str, str]], schema: dict[str, Any]) -> str:
        if isinstance(reply, Exception):
            raise reply
        return reply

    return chat


def test_the_committed_set_has_about_30_labelled_items() -> None:
    items = load_set(SET)
    assert 25 <= len(items) <= 40
    assert len({i.id for i in items}) == len(items)
    for item in items:
        assert {"incident.rule", "incident.asset"} <= set(item.required)
        assert all(p in flat(item.facts) for p in item.required), item.id


def test_template_is_fully_grounded_on_the_committed_set() -> None:
    """The fallback passes its own check on every item: a check of the checker."""
    t = template_score(load_set(SET))
    assert t["grounded_claim_rate"] == 1.0 and t["claims"] > 0


def test_recall_counts_required_paths_and_title_covers_rule_and_asset() -> None:
    s = template_summary(FACTS)  # cites incident.title and checks[0].failed_rows
    assert recall(s, ITEM.required) == 1.0
    s.claims = s.claims[:1]
    assert recall(s, ITEM.required) == pytest.approx(2 / 3)
    assert recall(s, ()) == 1.0


def test_scores_a_grounded_model() -> None:
    reply = json.dumps({"claims": [
        {"text": "r failed on silver/t for 4 of 9 rows.", "cites": ["incident.rule", "incident.asset",
                                                                    "checks[0].failed_rows", "checks[0].run.rows_in"]},
        {"text": "It was resolved.", "cites": ["incident.rule"]},
    ]})  # fmt: skip
    progress: list[str] = []
    score = evaluate([ITEM, ITEM], "m", _chat(reply), progress.append)
    d = score.as_dict()
    assert (d["items"], d["claims"], d["grounded_claims"], d["fallback_rate"]) == (2, 4, 2, 0.0)
    assert (
        d["grounded_claim_rate"] == 0.5 and d["schema_valid_rate"] == 1.0 and d["required_fact_recall"] == 1.0
    )
    assert d["latency_mean_s"] is not None and len(progress) == 2
    assert score.outputs[0]["dropped"][0]["reason"] == "states not in the cited facts: resolved"


def test_scores_invalid_and_unavailable_models() -> None:
    bad = evaluate([ITEM], "m", _chat("nope")).as_dict()
    assert bad["schema_valid_rate"] == 0.0 and bad["fallback_rate"] == 1.0 and bad["claims"] == 0
    off = evaluate([ITEM], "m", _chat(ModelError("down"))).as_dict()
    assert off["unavailable"] == 1 and off["latency_mean_s"] is None and off["grounded_claim_rate"] == 0.0


def test_report_table() -> None:
    score = evaluate([ITEM], "m", _chat("nope")).as_dict()
    text = report_markdown([score], template_score([ITEM]), 1)
    assert (
        "Labelled set: 1 incidents" in text
        and "| `m` | 0% | 0 |" in text
        and "| template (fallback) |" in text
    )


def test_cli_eval(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    class Fake:
        def __init__(self, url: str, model: str, *a: Any) -> None:
            self.model = model

        def available(self) -> bool:
            return self.model != "missing"

        def __call__(self, messages: list[dict[str, str]], schema: dict[str, Any]) -> str:
            raise ModelError("offline")

    monkeypatch.setattr(ollama, "OllamaChat", Fake)
    raw, table = tmp_path / "raw.json", tmp_path / "t.md"
    res = CliRunner().invoke(app, ["ai", "eval", "--models", "a,b", "--limit", "2", "--outputs", str(raw),
                                   "--out", str(table)])  # fmt: skip
    assert res.exit_code == 0, res.output
    assert "| `a` |" in table.read_text() and set(json.loads(raw.read_text())["outputs"]) == {"a", "b"}
    res = CliRunner().invoke(app, ["ai", "eval", "--models", "missing", "--json"])
    assert res.exit_code == 2 and "ollama pull missing" in res.output
    res = CliRunner().invoke(app, ["ai", "eval", "--set", str(tmp_path / "none.json")])
    assert res.exit_code == 2 and "cannot read" in res.output


def test_cli_summarize(monkeypatch: pytest.MonkeyPatch) -> None:
    from pactline.config import Settings
    from pactline.contracts.models import Severity
    from pactline.engine.runner import RuleResult, RunCounts, RunResult
    from pactline.store.runs import record_run

    res = RunResult("r", "c", "1.0.0", "t", "B-01", "succeeded", RunCounts(10, 7, 3, 0, 0),
                    rule_results=[RuleResult("t.v:range", "v", "range", Severity.ERROR, 3)])  # fmt: skip
    iid = record_run(Settings(), res, "load").opened[0]
    out = CliRunner().invoke(app, ["incidents", "summarize", str(iid)])  # Ollama unreachable in tests
    assert out.exit_code == 0, out.output
    assert f"incident #{iid} summary by template (model unavailable" in out.output
    assert "cites: incident.title, incident.severity, incident.status" in out.output

    reply = {"claims": [{"text": "t.v:range failed for 3 rows.", "cites": ["incident.rule", "checks[0].failed_rows"]},
                        {"text": "It is resolved.", "cites": ["incident.rule"]}]}  # fmt: skip
    monkeypatch.setattr(ollama, "from_settings", lambda s, model=None: _chat(json.dumps(reply)))
    out = CliRunner().invoke(app, ["incidents", "summarize", str(iid), "--model", "phi4-mini"])
    assert "summary by model phi4-mini:" in out.output and "1 model claim(s) dropped" in out.output
    data = json.loads(CliRunner().invoke(app, ["incidents", "summarize", str(iid), "--json"]).output)
    assert data["source"] == "model"
    missing = CliRunner().invoke(app, ["incidents", "summarize", "999"])
    assert missing.exit_code == 2 and "incident 999 not found" in missing.output
