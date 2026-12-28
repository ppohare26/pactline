"""Incident summaries (FR-20): a local model writes cited claims; a template is the fallback.

`summarize` asks the model (`ai.ollama`) for JSON matching `ModelOutput`, keeps only the claims
that pass the grounding check and falls back to `template_summary` when the model is off,
unreachable, returns invalid JSON, or has no grounded claim. The prompt holds the incident's
facts (`ai.facts`): metadata only, never data rows (T-AI-001).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from pactline.ai.facts import Facts, flat
from pactline.ai.grounding import ClaimCheck, check_claim, cited_value

TEMPLATE = "template"
EXAMPLE_REPLY = {
    "claims": [
        {
            "text": "pump_readings.flow:range failed on silver/pump_readings for 12 of 300 rows "
            "in batch PR-20250101T04.",
            "cites": ["incident.rule", "incident.asset", "checks[0].failed_rows", "checks[0].run.rows_in",
                      "checks[0].run.batch_id"],
        },
        {"text": "The incident is acknowledged.", "cites": ["incident.status"]},
    ]
}  # fmt: skip
SYSTEM_PROMPT = """You summarise data-quality incidents for an on-call data engineer.
Use ONLY the facts you are given. Write 2 to 5 claims, each one short sentence:
what failed and where; how bad; its state, and the root cause if incident.root_cause is given;
what is downstream.
How bad: when checks[0].detail is given, state it (it says what was observed against what was
expected); otherwise the failing rows out of the rows in the batch.

Say what failed the way its check kind (checks[0].kind) allows. Examples:
KIND_EXAMPLES_PLACEHOLDER
When checks[0].detail is given, say what failed with the detail, as these examples do.
Only a "rule" check counts failing rows: never write "N of M rows" for any other kind.
A freshness value is an age in hours, never a number of rows or events.

Rules:
- "cites" lists the fact paths a claim uses: only the path, the text left of the colon.
- Every number, name (asset, rule, batch) and state (open, acknowledged, resolved) in a claim
  must come from a fact it cites. Naming the asset means citing incident.asset; naming the rule
  means citing incident.rule; a count of downstream assets means citing blast_radius.count.
- Copy numbers and names exactly. Do not round, guess causes beyond incident.root_cause, or suggest
  fixes.
- Call the incident resolved or acknowledged only if incident.status says so.

Example facts:
incident.asset: "silver/pump_readings"
incident.rule: "pump_readings.flow:range"
incident.status: "acknowledged"
checks[0].failed_rows: 12
checks[0].run.rows_in: 300
checks[0].run.batch_id: "PR-20250101T04"
Example reply:
EXAMPLE_REPLY_PLACEHOLDER

Reply with JSON only."""
# What-failed claims by check kind (fictional facts): copying the one row-rule example above made
# the model write "0 of 107 rows" for checks that count no rows (ai-evaluation.md, known limit).
KIND_EXAMPLES = [
    ("rule", {"text": "pump_readings.flow:range failed on silver/pump_readings for 12 of 300 rows in batch "
              "PR-20250101T04.", "cites": ["incident.rule", "incident.asset", "checks[0].failed_rows",
              "checks[0].run.rows_in", "checks[0].run.batch_id"]}),
    ("volume (sla) without a detail", {"text": "pump_volume failed on silver/pump_readings: 900 rows arrived, "
                                       "above the expected 10 to 500.", "cites": ["incident.rule",
                                       "incident.asset", "checks[0].observed", "checks[0].threshold"]}),
    ("freshness (sla)", {"text": "pump_freshness failed on silver/pump_readings: newest event_time = "
                         "2025-01-01 03:00:00, as of 2025-01-01 09:00 UTC.", "cites": ["incident.rule",
                         "incident.asset", "checks[0].detail"]}),
    ("anomaly", {"text": "anomaly:mean:flow failed on silver/pump_readings: mean:flow = 3.2, expected 7.1 to "
                 "9.4.", "cites": ["incident.rule", "incident.asset", "checks[0].detail"]}),
    ("schema", {"text": "pump_readings.flow:schema.missing_required failed on silver/pump_readings in batch "
                "PR-20250101T05: column 'flow' is missing.", "cites": ["incident.rule",
                "incident.asset", "checks[0].detail", "checks[0].run.batch_id"]}),
]  # fmt: skip
SYSTEM_PROMPT = SYSTEM_PROMPT.replace("EXAMPLE_REPLY_PLACEHOLDER", json.dumps(EXAMPLE_REPLY)).replace(
    "KIND_EXAMPLES_PLACEHOLDER", "\n".join(f"- {kind}: {json.dumps(claim)}" for kind, claim in KIND_EXAMPLES)
)


class ModelClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=400)
    cites: list[str] = Field(min_length=1, max_length=8)


class ModelOutput(BaseModel):
    """What the model must return (sent to Ollama as the JSON schema of its output)."""

    model_config = ConfigDict(extra="forbid")
    claims: list[ModelClaim] = Field(min_length=1, max_length=6)


def output_schema() -> dict[str, Any]:
    return ModelOutput.model_json_schema()


def prompt_messages(facts: Facts) -> list[dict[str, str]]:
    lines = [f"{path}: {json.dumps(value, default=str)}" for path, value in flat(facts).items()]
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "Facts:\n" + "\n".join(lines)},
    ]


@dataclass
class Summary:
    source: str  # "model" or "template"
    claims: list[ClaimCheck]
    model: str | None = None
    generated_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    latency_s: float | None = None
    dropped: list[ClaimCheck] = field(default_factory=list)  # ungrounded model claims
    fallback_reason: str | None = None  # why the template was used instead of the model

    def as_json(self, facts: Mapping[str, Any]) -> dict[str, Any]:
        """Stored in `incident.ai_summary` and served by the API: each claim with its cited values."""
        return {
            "source": self.source,
            "model": self.model,
            "generated_at": self.generated_at.isoformat(),
            "latency_s": self.latency_s,
            "fallback_reason": self.fallback_reason,
            "dropped_claims": len(self.dropped),
            "claims": [
                {"text": c.text, "cites": [{"field": p, "value": cited_value(p, facts)} for p in c.cites]}
                for c in self.claims
            ],
        }


def _claim(text: str, cites: list[str], facts: Mapping[str, Any]) -> ClaimCheck:
    return check_claim(text, cites, facts)


def template_summary(facts: Facts, reason: str | None = None) -> Summary:
    """Deterministic claims built from the facts; grounded by construction (and checked)."""
    f = flat(facts)
    inc = facts["incident"]
    claims = [
        _claim(f"{inc['title']} (severity {inc['severity']}, status {inc['status']}).",
               ["incident.title", "incident.severity", "incident.status"], f),
        _claim(f"Seen {inc['occurrences']} time(s) since {inc['opened_at']}; last seen {inc['last_seen_at']}.",
               ["incident.occurrences", "incident.opened_at", "incident.last_seen_at"], f),
    ]  # fmt: skip
    if facts["checks"]:
        c, p = facts["checks"][0], "checks[0]"
        run = c.get("run", {})
        if c.get("failed_rows") and run.get("rows_in"):
            text = (
                f"Latest failure: {c['failed_rows']} of {run['rows_in']} rows "
                f"in batch {run['batch_id']} failed {c['key']}."
            )
            claims.append(
                _claim(text, [f"{p}.failed_rows", f"{p}.run.rows_in", f"{p}.run.batch_id", f"{p}.key"], f)
            )
        elif c.get("detail"):
            cites = [f"{p}.key", f"{p}.detail"] + ([f"{p}.run.batch_id"] if run.get("batch_id") else [])
            where = f" in batch {run['batch_id']}" if run.get("batch_id") else ""
            claims.append(_claim(f"Latest failure{where}: {c['key']}: {c['detail']}", cites, f))
    radius = facts["blast_radius"]
    if radius["count"]:
        shown = radius["assets"]
        more = f" and {radius['count'] - len(shown)} more" if radius["count"] > len(shown) else ""
        claims.append(_claim(
            f"{radius['count']} downstream asset(s) may be affected: {', '.join(shown)}{more}.",
            ["blast_radius.count", *[f"blast_radius.assets[{i}]" for i in range(len(shown))]], f))  # fmt: skip
    else:
        claims.append(_claim("No downstream asset is recorded in the lineage.", ["blast_radius.count"], f))
    if inc.get("root_cause"):
        claims.append(_claim(f"Root cause recorded: {inc['root_cause']}", ["incident.root_cause"], f))
    return Summary(TEMPLATE, claims, fallback_reason=reason)


class ModelError(RuntimeError):
    """The model could not be reached or did not answer (timeouts included)."""


Chat = Callable[[list[dict[str, str]], dict[str, Any]], str]  # (messages, JSON schema) -> reply text


def parse_output(reply: str) -> ModelOutput:
    return ModelOutput.model_validate_json(reply.strip())


def summarize(facts: Facts, chat: Chat | None, model: str | None) -> Summary:
    """The model's grounded claims, or the template with the reason it was used."""
    if chat is None or not model:
        return template_summary(facts, "model disabled")
    started = time.perf_counter()
    try:
        reply = chat(prompt_messages(facts), output_schema())
    except ModelError as exc:
        return template_summary(facts, f"model unavailable: {exc}")
    latency = round(time.perf_counter() - started, 3)
    try:
        output = parse_output(reply)
    except ValidationError as exc:
        s = template_summary(facts, f"invalid model output ({exc.error_count()} errors)")
        s.model, s.latency_s = model, latency
        return s
    f = flat(facts)
    checked = [check_claim(c.text, c.cites, f) for c in output.claims]
    kept = [c for c in checked if c.grounded]
    dropped = [c for c in checked if not c.grounded]
    if not kept:
        s = template_summary(facts, "no grounded claim in the model output")
        s.model, s.latency_s, s.dropped = model, latency, dropped
        return s
    return Summary("model", kept, model=model, latency_s=latency, dropped=dropped)
