"""Build the labelled incident set for the summary evaluation (FR-20, T-AI-003).

    PYTHONPATH=. uv run python scripts/build_ai_evalset.py [--out evaluation/ai/incidents.json]

Two seeded pipeline runs on synthetic C-MAPSS-shaped files (the test suite's generator; no NASA
download, nothing real) inject the fault scenarios, then the incidents they open are read back as
facts (`pactline.ai.facts`): metadata only. Lifecycle variants (acknowledged; resolved with a
root cause) bring the set to about 30. Wall-clock times are replaced by times derived from the
batch, so the file is the same on every rebuild. Every organisation, base and serial is fictional.
"""

from __future__ import annotations

import argparse
import copy
import json
import re
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlalchemy import select  # noqa: E402
from tests.pipeline_helpers import make_pipeline, write_synthetic_cmapss  # noqa: E402

from pactline.ai.facts import incident_facts  # noqa: E402
from pactline.pipelines import gold  # noqa: E402
from pactline.sources import faults  # noqa: E402
from pactline.store import lineage  # noqa: E402
from pactline.store.db import session  # noqa: E402
from pactline.store.models import Incident  # noqa: E402

START = date(2026, 1, 1)
RUNS = {
    "faults": (2, ("dq09-outage@2026-01-01T12", "dq04-new-column@2026-01-02T01", "dq05-missing-column@2026-01-02T03",
                   "dq19-type-change@2026-01-02T05", "dq10-volume-drop@2026-01-02T07", "dq06-unit-switch@2026-01-02T10",
                   "dq08-duplicate-batch@2026-01-02T12", "cmms-new-type@2026-01-01", "dq11-missing-engine@2026-01-02")),
    "sequence": (6, ("dq07-stuck-sensor@2026-01-01T06", "dq16-cycle-reset@2026-01-02T04",
                     "dq17-late-beyond-window@2026-01-02T08", "dq18-t50-spike@2026-01-05T14")),
}  # fmt: skip
ROOT_CAUSES = (  # (part of the rule key, a plausible cause for that kind of failure); first match wins
    ("work_order_type", "The CMMS added a new work-order type before the contract was updated."),
    ("engine_serial:fk", "The asset registry export skipped one engine after a base transfer; re-exported."),
    (":schema.", "An upstream schema change shipped without notice; reverted."),
    ("anomaly:mean:", "A gateway firmware update changed the unit of one sensor; rolled back by the vendor."),
    ("t50_lpt_outlet_temp_r:range", "A gateway firmware update changed the unit of one sensor; rolled back."),
    ("anomaly:rows_distinct", "A network fault dropped most readings of one hour at the gateway."),
    (
        "tel_batch_volume",
        "A gateway lost its uplink for several hours; the backlog was delivered on reconnection.",
    ),
    (
        "tel_freshness",
        "A gateway lost its uplink for several hours; the backlog was delivered on reconnection.",
    ),
    ("tel_cycle_monotonic", "A maintenance record reset the cycle counter by mistake; corrected at source."),
    ("tel_late_arrival", "The gateway's buffer was replayed after a restart."),
    ("tel_t50_spike", "A loose thermocouple connector caused a one-cycle spike; reseated."),
    ("tel_stuck_sensor", "A sensor harness fault froze one channel; the sensor was replaced."),
)


def root_cause(rule_key: str) -> str:
    return next(cause for part, cause in ROOT_CAUSES if part in rule_key)


BATCH = re.compile(r"^(?:GW-(\d{8})T(\d{2})|[A-Z]+-(\d{8}))$")


def batch_time(batch_id: str | None) -> datetime | None:
    m = BATCH.match(batch_id or "")
    if not m:
        return None
    if m.group(1):
        return datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H") + timedelta(hours=1)
    return datetime.strptime(m.group(3), "%Y%m%d") + timedelta(hours=6)


def stamp(t: datetime) -> str:
    return t.strftime("%Y-%m-%d %H:%M UTC")


def fix_times(facts: dict[str, Any]) -> dict[str, Any]:
    times = [t for c in facts["checks"] if (t := batch_time(c.get("run", {}).get("batch_id")))]
    first = min(times) if times else datetime(2026, 1, 2, 9)
    last = max(times) if times else first
    inc = facts["incident"]
    inc["opened_at"], inc["last_seen_at"] = stamp(first), stamp(last)
    for c in facts["checks"]:
        t = batch_time(c.get("run", {}).get("batch_id"))
        c["evaluated_at"] = stamp(t or last)
    if "last_event_at" in facts["timeline"]:
        facts["timeline"]["last_event_at"] = stamp(last)
    return facts


def required(facts: dict[str, Any]) -> list[str]:
    out = ["incident.rule", "incident.asset"]
    if facts["checks"]:
        c = facts["checks"][0]
        out.append(
            next(
                f"checks[0].{k}" for k in ("failed_rows", "observed", "detail", "key") if c.get(k) is not None
            )
        )
    if facts["incident"]["status"] != "open":
        out.append("incident.status")
    if facts["incident"].get("root_cause"):
        out.append("incident.root_cause")
    if facts["blast_radius"]["count"]:
        out.append("blast_radius.count")
    return out


def variant(facts: dict[str, Any], status: str, root_cause: str | None) -> dict[str, Any]:
    f = copy.deepcopy(facts)
    inc, tl = f["incident"], f["timeline"]
    last = datetime.strptime(inc["last_seen_at"], "%Y-%m-%d %H:%M UTC")
    inc["status"] = status
    inc["acknowledged_at"] = stamp(last + timedelta(hours=1))
    tl["acknowledged_events"] = 1
    tl["last_event"], tl["last_event_at"] = "acknowledged", inc["acknowledged_at"]
    if status == "resolved":
        inc["resolved_at"] = stamp(last + timedelta(hours=4))
        inc["root_cause"] = root_cause
        tl["resolved_events"] = 1
        tl["last_event"], tl["last_event_at"] = "resolved", inc["resolved_at"]
    f["timeline"] = dict(sorted(tl.items(), key=lambda kv: kv[0]))
    return f


def collect(work: Path) -> list[tuple[str, dict[str, Any]]]:
    cmapss = write_synthetic_cmapss(work / "cmapss")
    out = []
    for name, (days, chosen) in RUNS.items():
        root = work / name
        pipe = make_pipeline(root, cmapss, days=days, faults=[faults.parse(f, START) for f in chosen])
        pipe.run_days(START, days)
        gold.build(pipe.settings)
        with session(pipe.settings) as s:
            lineage.replace_edges(s, lineage.graph_edges(pipe.settings))
        with session(pipe.settings) as s:
            for incident in s.scalars(select(Incident).order_by(Incident.id)):
                out.append((f"{name}:{incident.rule_key}", fix_times(incident_facts(s, incident))))
    return out


def build(work: Path) -> dict[str, Any]:
    base = collect(work)
    items: list[dict[str, Any]] = []
    for i, (scenario, facts) in enumerate(base):
        facts["incident"]["id"] = i + 1
        items.append({"id": f"E{len(items) + 1:02d}", "scenario": scenario, "state": "open", "facts": facts})
    for i, (scenario, facts) in enumerate(base):
        status = "acknowledged" if i % 2 == 0 else "resolved"
        cause = root_cause(facts["incident"]["rule"]) if status == "resolved" else None
        items.append({"id": f"E{len(items) + 1:02d}", "scenario": scenario, "state": status,
                      "facts": variant(facts, status, cause)})  # fmt: skip
    for item in items:
        item["required"] = required(item["facts"])
    return {
        "description": "Labelled incident facts for the summary evaluation (FR-20). Synthetic, fictional; "
        "built by scripts/build_ai_evalset.py.",
        "items": items,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=ROOT / "evaluation" / "ai" / "incidents.json")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        data = build(Path(tmp))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(data, indent=1, sort_keys=False) + "\n", encoding="utf-8")
    print(f"{len(data['items'])} items -> {args.out}")


if __name__ == "__main__":
    main()
