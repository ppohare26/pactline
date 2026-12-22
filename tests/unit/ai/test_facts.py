"""Incident facts: metadata only, read from the store (FR-20, T-AI-001)."""

from __future__ import annotations

import ast
import inspect

from pactline.ai import facts as facts_module
from pactline.ai.facts import MAX_CHECKS, flat, flatten, incident_facts
from pactline.config import Settings
from pactline.contracts.models import Severity
from pactline.engine.runner import RuleResult, RunCounts, RunResult
from pactline.store import incidents, lineage
from pactline.store.db import session
from pactline.store.lineage import Edge
from pactline.store.models import Incident
from pactline.store.runs import record_run


def _fail(settings: Settings, batch: str, rows: int = 3) -> int:
    rules = [RuleResult("t.v:range", "v", "range", Severity.ERROR, rows)]
    res = RunResult(
        "r", "c", "1.0.0", "t", batch, "succeeded", RunCounts(10, 10 - rows, rows, 0, 0), rule_results=rules
    )
    return record_run(settings, res, "load").opened[0]


def test_facts_hold_the_incident_its_checks_timeline_and_blast_radius() -> None:
    settings = Settings()
    iid = _fail(settings, "B-01")
    for i in range(2, 6):
        _fail(settings, f"B-0{i}", rows=i)
    with session(settings) as s:
        lineage.replace_edges(s, [Edge("silver/t", "gold/a", "dbt"), Edge("gold/a", "gold/b", "dbt")])
        incidents.change(s, iid, "acknowledged", "Sensor swapped.", actor="api")
    with session(settings) as s:
        incident = s.get(Incident, iid)
        assert incident is not None
        f = incident_facts(s, incident)
    assert f["incident"]["rule"] == "t.v:range" and f["incident"]["asset"] == "silver/t"
    assert f["incident"]["status"] == "acknowledged" and f["incident"]["root_cause"] == "Sensor swapped."
    assert f["incident"]["occurrences"] == 5 and f["incident"]["opened_at"].endswith(" UTC")
    assert f["timeline"]["opened_events"] == 1 and f["timeline"]["recurred_events"] == 4
    assert f["timeline"]["last_event"] == "acknowledged"
    assert len(f["checks"]) == MAX_CHECKS  # newest first
    assert [c["run"]["batch_id"] for c in f["checks"]] == ["B-05", "B-04", "B-03"]
    assert f["checks"][0]["failed_rows"] == 5 and f["checks"][0]["run"]["rows_in"] == 10
    assert f["blast_radius"] == {"count": 2, "assets": ["gold/a", "gold/b"]}


def test_facts_never_read_the_warehouse() -> None:
    """T-AI-001: the builder takes a metadata-store session only, and its module imports nothing
    that reads data rows (no DuckDB, no engine, no pipelines)."""
    params = list(inspect.signature(incident_facts).parameters)
    assert params == ["s", "incident"]
    tree = ast.parse(inspect.getsource(facts_module))
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert not {m for m in imported if m.startswith(("duckdb", "pactline.engine", "pactline.pipelines"))}


def test_flatten_paths() -> None:
    nested = {"a": {"b": 1, "c": [10, {"d": "x"}]}, "e": float("nan"), "f": None}
    assert dict(flatten(nested)) == {"a.b": 1, "a.c[0]": 10, "a.c[1].d": "x", "e": "nan", "f": None}
    assert flat({"x": [1]}) == {"x[0]": 1}
