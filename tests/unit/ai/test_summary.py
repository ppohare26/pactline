"""Incident summaries: prompt contents, output schema, grounding filter and template fallback
(FR-20; T-AI-001, T-AI-002, T-AI-004)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from pactline.ai.facts import flat
from pactline.ai.summary import (
    SYSTEM_PROMPT,
    ModelError,
    output_schema,
    prompt_messages,
    summarize,
    template_summary,
)

FACTS: dict[str, Any] = {
    "incident": {
        "id": 7, "title": "tel_t50_range failed on silver/engine_telemetry", "asset": "silver/engine_telemetry",
        "rule": "tel_t50_range", "severity": "high", "status": "open", "opened_at": "2026-01-02 11:00 UTC",
        "last_seen_at": "2026-01-02 13:00 UTC", "occurrences": 2,
    },
    "timeline": {"opened_events": 1, "recurred_events": 1, "last_event": "recurred",
                 "last_event_at": "2026-01-02 13:00 UTC"},
    "checks": [{"kind": "rule", "key": "tel_t50_range", "severity": "error", "passed": False, "failed_rows": 44,
                "run": {"batch_id": "GW-20260102T12", "status": "succeeded", "rows_in": 90, "rows_valid": 46,
                        "rows_quarantined": 44, "rows_deduplicated": 0}}],
    "blast_radius": {"count": 2, "assets": ["gold/fct_flight_cycle", "gold/ml_rul_features"]},
}  # fmt: skip

GOOD = {
    "claims": [
        {"text": "tel_t50_range failed on silver/engine_telemetry for 44 of 90 rows in batch GW-20260102T12.",
         "cites": ["incident.rule", "incident.asset", "checks[0].failed_rows", "checks[0].run.rows_in",
                   "checks[0].run.batch_id"]},
        {"text": "It has been seen 2 times.", "cites": ["incident.occurrences"]},
    ]
}  # fmt: skip


def _chat(reply: str | Exception) -> Any:
    calls: list[tuple[list[dict[str, str]], dict[str, Any]]] = []

    def chat(messages: list[dict[str, str]], schema: dict[str, Any]) -> str:
        calls.append((messages, schema))
        if isinstance(reply, Exception):
            raise reply
        return reply

    chat.calls = calls  # type: ignore[attr-defined]
    return chat


def test_prompt_holds_the_metadata_facts_and_nothing_else() -> None:
    """T-AI-001: every line of the user message is one fact path from the incident's metadata."""
    system, user = prompt_messages(FACTS)
    assert system == {"role": "system", "content": SYSTEM_PROMPT}
    lines = user["content"].splitlines()
    assert lines[0] == "Facts:"
    paths = [line.split(": ", 1)[0] for line in lines[1:]]
    assert paths == list(flat(FACTS))
    assert "checks[0].failed_rows: 44" in lines and 'incident.asset: "silver/engine_telemetry"' in lines


def test_the_output_schema_is_strict() -> None:
    schema = output_schema()
    assert schema["required"] == ["claims"] and schema["additionalProperties"] is False


def test_a_grounded_model_reply_is_kept() -> None:
    """T-AI-002: the reply validates against the schema and each kept claim cites existing facts."""
    chat = _chat(json.dumps(GOOD))
    s = summarize(FACTS, chat, "m")
    assert s.source == "model" and s.model == "m" and s.fallback_reason is None and s.latency_s is not None
    assert [c.text for c in s.claims] == [c["text"] for c in GOOD["claims"]]
    out = s.as_json(flat(FACTS))
    assert out["claims"][0]["cites"][2] == {"field": "checks[0].failed_rows", "value": 44}
    assert out["dropped_claims"] == 0
    messages, schema = chat.calls[0]
    assert schema == output_schema() and messages[1]["content"].startswith("Facts:")


def test_a_list_cited_whole_is_kept_and_served_with_its_values() -> None:
    reply = {"claims": [{"text": "Downstream: gold/fct_flight_cycle and gold/ml_rul_features.",
                         "cites": ["blast_radius.assets"]}]}  # fmt: skip
    s = summarize(FACTS, _chat(json.dumps(reply)), "m")
    assert s.source == "model" and len(s.claims) == 1
    cite = s.as_json(flat(FACTS))["claims"][0]["cites"][0]
    assert cite == {
        "field": "blast_radius.assets",
        "value": ["gold/fct_flight_cycle", "gold/ml_rul_features"],
    }


def test_ungrounded_claims_are_dropped_and_counted() -> None:
    reply = {
        "claims": [*GOOD["claims"], {"text": "It was resolved after 3 hours.", "cites": ["incident.status"]}]
    }
    s = summarize(FACTS, _chat(json.dumps(reply)), "m")
    assert s.source == "model" and len(s.claims) == 2 and len(s.dropped) == 1
    assert "3" in s.dropped[0].unsupported_numbers and s.dropped[0].unsupported_states == ("resolved",)


def test_no_grounded_claim_falls_back_to_the_template() -> None:
    reply = {"claims": [{"text": "Everything is fine after 99 checks.", "cites": ["incident.status"]}]}
    s = summarize(FACTS, _chat(json.dumps(reply)), "m")
    assert s.source == "template" and s.fallback_reason == "no grounded claim in the model output"
    assert s.model == "m" and len(s.dropped) == 1


@pytest.mark.parametrize(
    "reply", ["not json", '{"claims": []}', '{"claims": [{"text": "x"}]}', '{"extra": 1}']
)
def test_invalid_output_falls_back_to_the_template(reply: str) -> None:
    s = summarize(FACTS, _chat(reply), "m")
    assert s.source == "template" and str(s.fallback_reason).startswith("invalid model output")


def test_model_unavailable_falls_back_to_the_template() -> None:
    """T-AI-004: the incident still has a summary."""
    s = summarize(FACTS, _chat(ModelError("ConnectError calling http://127.0.0.1:11434")), "m")
    assert (
        s.source == "template"
        and s.fallback_reason == "model unavailable: ConnectError calling http://127.0.0.1:11434"
    )
    assert s.claims and all(c.grounded for c in s.claims)


def test_model_disabled_uses_the_template() -> None:
    assert summarize(FACTS, None, "m").fallback_reason == "model disabled"
    assert summarize(FACTS, _chat("{}"), None).fallback_reason == "model disabled"


def test_template_claims_are_all_grounded() -> None:
    s = template_summary(FACTS)
    assert s.source == "template" and all(c.grounded for c in s.claims), [c.reason for c in s.claims]
    texts = [c.text for c in s.claims]
    assert texts[0] == "tel_t50_range failed on silver/engine_telemetry (severity high, status open)."
    assert "Latest failure: 44 of 90 rows in batch GW-20260102T12 failed tel_t50_range." in texts
    assert texts[-1].startswith("2 downstream asset(s) may be affected: gold/fct_flight_cycle")


def test_template_variants() -> None:
    no_rows = {**FACTS, "checks": [{"key": "tel_freshness", "detail": "observed 7.0 h, limit 2 h",
                                     "run": {"batch_id": "GW-20260101T18"}}],
               "blast_radius": {"count": 0, "assets": []},
               "incident": {**FACTS["incident"], "root_cause": "Gateway uplink lost."}}  # fmt: skip
    s = template_summary(no_rows, "model disabled")
    texts = [c.text for c in s.claims]
    assert "Latest failure in batch GW-20260101T18: tel_freshness: observed 7.0 h, limit 2 h" in texts
    assert "No downstream asset is recorded in the lineage." in texts
    assert texts[-1] == "Root cause recorded: Gateway uplink lost."
    assert all(c.grounded for c in s.claims) and s.fallback_reason == "model disabled"
    many = {**FACTS, "checks": [], "blast_radius": {"count": 10, "assets": ["gold/a", "gold/b"]}}
    assert template_summary(many).claims[-1].text.endswith("gold/a, gold/b and 8 more.")


def test_each_kind_example_in_the_prompt_is_grounded() -> None:
    """The worked examples must pass the checker, or the prompt teaches claims that get dropped."""
    from pactline.ai.grounding import check_claim
    from pactline.ai.summary import KIND_EXAMPLES, SYSTEM_PROMPT

    base = {"incident.asset": "silver/pump_readings", "checks[0].run.batch_id": "PR-20250101T04"}
    facts = {
        "rule": {**base, "incident.rule": "pump_readings.flow:range", "checks[0].failed_rows": 12,
                 "checks[0].run.rows_in": 300},
        "volume (sla) without a detail": {**base, "incident.rule": "pump_volume", "checks[0].observed": 900,
                                          "checks[0].threshold[0]": 10, "checks[0].threshold[1]": 500},
        "freshness (sla)": {**base, "incident.rule": "pump_freshness",
                            "checks[0].detail": "newest event_time = 2025-01-01 03:00:00, as of 2025-01-01 09:00 UTC"},
        "anomaly": {**base, "incident.rule": "anomaly:mean:flow",
                    "checks[0].detail": "mean:flow = 3.2, expected 7.1 to 9.4"},
        "schema": {**base, "incident.rule": "pump_readings.flow:schema.missing_required",
                   "checks[0].detail": "column 'flow' is missing", "checks[0].run.batch_id": "PR-20250101T05"},
    }  # fmt: skip
    assert [k for k, _ in KIND_EXAMPLES] == list(facts)
    for kind, claim in KIND_EXAMPLES:
        c = check_claim(claim["text"], claim["cites"], facts[kind])
        assert c.grounded, (kind, c.reason)
        assert claim["text"] in SYSTEM_PROMPT
