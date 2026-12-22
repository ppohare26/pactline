"""Evaluate summary models on the labelled incident set (FR-20, T-AI-003).

Each item of `evaluation/ai/incidents.json` holds an incident's facts and its labels:

* `required`: fact paths a good summary cites (what failed, where, how bad, its state, the
  root cause and blast radius when there is one). `incident.title` covers both
  `incident.rule` and `incident.asset`, since it names both.

Measured per model, over every item:

* schema-valid rate: replies that parse as `ModelOutput`;
* grounded-claim rate: grounded claims / all claims the model wrote (target >= 90%);
* fallback rate: items where the template had to be used;
* required-fact recall: required paths cited by the kept claims;
* latency: mean and worst seconds per summary.

Meaning is not measured here: a grounded claim can still misread a fact. The report adds a
reviewed sample for that (docs/qa/ai-evaluation.md).
"""

from __future__ import annotations

import json
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pactline.ai.summary import Chat, Summary, summarize

TITLE_COVERS = {"incident.rule", "incident.asset"}


@dataclass(frozen=True)
class Item:
    id: str
    scenario: str
    facts: dict[str, Any]
    required: tuple[str, ...]


def load_set(path: Path) -> list[Item]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return [Item(d["id"], d["scenario"], d["facts"], tuple(d["required"])) for d in data["items"]]


def recall(summary: Summary, required: Sequence[str]) -> float:
    if not required:
        return 1.0
    cited = {p for c in summary.claims for p in c.cites}
    if "incident.title" in cited:
        cited |= TITLE_COVERS
    return sum(1 for r in required if r in cited) / len(required)


@dataclass
class ModelScore:
    model: str
    items: int = 0
    schema_valid: int = 0
    claims: int = 0
    grounded: int = 0
    fallbacks: int = 0
    unavailable: int = 0
    recalls: list[float] = field(default_factory=list)
    latencies: list[float] = field(default_factory=list)
    outputs: list[dict[str, Any]] = field(default_factory=list)

    @property
    def grounded_rate(self) -> float:
        return self.grounded / self.claims if self.claims else 0.0

    def as_dict(self) -> dict[str, Any]:
        lat = self.latencies
        return {
            "model": self.model, "items": self.items, "unavailable": self.unavailable,
            "schema_valid_rate": round(self.schema_valid / self.items, 4) if self.items else 0.0,
            "claims": self.claims, "grounded_claims": self.grounded,
            "grounded_claim_rate": round(self.grounded_rate, 4),
            "fallback_rate": round(self.fallbacks / self.items, 4) if self.items else 0.0,
            "required_fact_recall": round(statistics.fmean(self.recalls), 4) if self.recalls else 0.0,
            "latency_mean_s": round(statistics.fmean(lat), 2) if lat else None,
            "latency_max_s": round(max(lat), 2) if lat else None,
        }  # fmt: skip


def evaluate(
    items: Sequence[Item],
    model: str,
    chat: Chat,
    progress: Callable[[str], None] | None = None,
) -> ModelScore:
    score = ModelScore(model)
    for item in items:
        s = summarize(item.facts, chat, model)
        score.items += 1
        reason = s.fallback_reason or ""
        if reason.startswith("model unavailable"):
            score.unavailable += 1
        else:
            if not reason.startswith("invalid model output"):
                score.schema_valid += 1
                score.claims += len(s.dropped) + (len(s.claims) if s.source == "model" else 0)
                score.grounded += len(s.claims) if s.source == "model" else 0
            if s.latency_s is not None:
                score.latencies.append(s.latency_s)
        if s.source != "model":
            score.fallbacks += 1
        score.recalls.append(recall(s, item.required))
        score.outputs.append(
            {
                "item": item.id, "scenario": item.scenario, "source": s.source, "fallback_reason": s.fallback_reason,
                "latency_s": s.latency_s,
                "kept": [{"text": c.text, "cites": list(c.cites)} for c in s.claims],
                "dropped": [{"text": c.text, "cites": list(c.cites), "reason": c.reason} for c in s.dropped],
            }
        )  # fmt: skip
        if progress:
            progress(
                f"{model} {item.id}: {s.source} {s.latency_s}s kept={len(s.claims)} dropped={len(s.dropped)}"
            )
    return score


def template_score(items: Sequence[Item]) -> dict[str, Any]:
    """The fallback on the same set: every claim must be grounded (a check of the checker)."""
    from pactline.ai.summary import template_summary

    claims = grounded = 0
    recalls = []
    for item in items:
        s = template_summary(item.facts)
        claims += len(s.claims)
        grounded += sum(c.grounded for c in s.claims)
        recalls.append(recall(s, item.required))
    return {
        "model": "template", "items": len(items), "claims": claims, "grounded_claims": grounded,
        "grounded_claim_rate": round(grounded / claims, 4) if claims else 0.0,
        "required_fact_recall": round(statistics.fmean(recalls), 4) if recalls else 0.0,
    }  # fmt: skip


def report_markdown(scores: Sequence[dict[str, Any]], template: dict[str, Any], set_size: int) -> str:
    lines = [
        f"Labelled set: {set_size} incidents. Target: grounded-claim rate >= 90%.",
        "",
        "| Model | Schema-valid | Claims | Grounded-claim rate | Fallback rate | Required-fact recall "
        "| Latency mean / max (s) |",
        "|---|---|---|---|---|---|---|",
    ]
    for s in scores:
        lines.append(
            f"| `{s['model']}` | {s['schema_valid_rate']:.0%} | {s['claims']} | {s['grounded_claim_rate']:.1%} "
            f"| {s['fallback_rate']:.0%} | {s['required_fact_recall']:.0%} "
            f"| {s['latency_mean_s']} / {s['latency_max_s']} |"
        )
    lines.append(
        f"| template (fallback) | n/a | {template['claims']} | {template['grounded_claim_rate']:.1%} | n/a "
        f"| {template['required_fact_recall']:.0%} | ~0 |"
    )
    return "\n".join(lines) + "\n"
