"""Fault injection through the whole pipeline (test plan §3): DQ-04 to DQ-11, DQ-19, the demo's
new work-order type, and replay after a fix (DQ-14, T-ENG-040 at pipeline level).

One faulted two-day run serves every scenario; each scenario sits on its own partitions so they
do not interact. Tests that change the warehouse work on a copy.
"""

from __future__ import annotations

import dataclasses
import shutil
from collections.abc import Iterator
from datetime import date, datetime
from pathlib import Path

import duckdb
import pytest
import yaml

from pactline.contracts.loader import load_contracts
from pactline.engine.replay import NOTHING_TO_REPLAY
from pactline.pipelines.core import DayResult, PartitionResult, Pipeline
from pactline.pipelines.recovery import quarantine_summary, replay_batches
from pactline.pipelines.specs import REGISTRY, TELEMETRY
from pactline.sources import faults
from pactline.sources.faults import STUCK_COLUMN, T50
from tests.pipeline_helpers import ROOT, make_pipeline, store_rows

START = date(2026, 1, 1)
DAY2 = date(2026, 1, 2)
FAULTS = (
    "dq09-outage@2026-01-01T12",  # T12-T17 missing, backlog at T18
    "dq04-new-column@2026-01-02T01",
    "dq05-missing-column@2026-01-02T03",
    "dq19-type-change@2026-01-02T05",
    "dq10-volume-drop@2026-01-02T07",
    "dq06-unit-switch@2026-01-02T10",
    "dq08-duplicate-batch@2026-01-02T12",
    "cmms-new-type@2026-01-01",
    "dq11-missing-engine@2026-01-02",
)


@dataclasses.dataclass
class Faulted:
    root: Path
    pipe: Pipeline
    days: list[DayResult]

    def partition(self, batch_id: str) -> PartitionResult:
        return next(p for d in self.days for p in d.partitions if p.batch_id == batch_id)


@pytest.fixture(scope="module")
def faulted(tmp_path_factory: pytest.TempPathFactory, cmapss_dir: Path) -> Faulted:
    root = tmp_path_factory.mktemp("faulted")
    parsed = [faults.parse(f, START) for f in FAULTS]
    pipe = make_pipeline(root, cmapss_dir, faults=parsed)
    return Faulted(root, pipe, pipe.run_days(START, 2))


@pytest.fixture
def con(faulted: Faulted) -> Iterator[duckdb.DuckDBPyConnection]:
    c = duckdb.connect(str(faulted.pipe.settings.warehouse_path), read_only=True)
    yield c
    c.close()


def _copy(faulted: Faulted, target: Path, cmapss_dir: Path, **extra: object) -> Pipeline:
    """An unfaulted pipeline over a copy of the faulted warehouse and landing zone."""
    shutil.copytree(faulted.root / "warehouse", target / "warehouse")
    shutil.copytree(faulted.root / "landing", target / "landing")
    shutil.copyfile(faulted.root / "metadata.sqlite", target / "metadata.sqlite")
    return make_pipeline(target, cmapss_dir, **extra)  # type: ignore[arg-type]


def _rules(p: PartitionResult) -> dict[str, int]:
    return {r.key: r.failed_rows for r in p.silver.rule_results if r.failed_rows}


def _breached(p: PartitionResult, kind: str) -> bool:
    return any(s.breached for s in p.sla if s.kind == kind)


# ---------------------------------------------------------------- the clean baseline
def test_a_clean_partition_breaches_nothing(faulted: Faulted) -> None:
    p = faulted.partition("GW-20260101T02")
    assert p.silver.status == "succeeded" and p.silver.counts.rows_quarantined == 0
    assert not any(s.breached for s in p.sla) and p.incidents == []


# ---------------------------------------------------------------- DQ-04 schema drift
def test_dq04_new_column_is_recorded_as_drift_and_rows_load(
    faulted: Faulted, con: duckdb.DuckDBPyConnection
) -> None:
    p = faulted.partition("GW-20260102T01")
    assert p.silver.status == "succeeded"
    drift = [f for f in p.silver.schema_findings if f.kind == "drift_extra"]
    assert [f.column for f in drift] == ["t99_vibration_ips"] and not drift[0].blocking
    assert p.silver.counts.rows_valid > 0 and p.incidents == []
    cols = {r[0] for r in con.execute("DESCRIBE bronze.engine_telemetry").fetchall()}
    assert "t99_vibration_ips" in cols  # bronze keeps it; silver follows the contract
    assert "t99_vibration_ips" not in {
        r[0] for r in con.execute("DESCRIBE silver.engine_telemetry").fetchall()
    }
    # The next batch did not send it, so it is not drift there.
    assert faulted.partition("GW-20260102T02").silver.schema_findings == []


# ---------------------------------------------------------------- DQ-05 missing required column
def test_dq05_missing_required_column_blocks_the_batch(
    faulted: Faulted, con: duckdb.DuckDBPyConnection
) -> None:
    p = faulted.partition("GW-20260102T03")
    assert p.silver.status == "blocked"
    assert [(f.kind, f.column, f.blocking) for f in p.silver.schema_findings] == [
        ("missing_required", T50, True)
    ]
    assert p.silver.counts.rows_valid == 0 and p.silver.counts.rows_quarantined == 0
    assert [(i.severity, i.rule) for i in p.incidents] == [
        ("critical", f"engine_telemetry.{T50}:schema.missing_required")
    ]
    n = con.execute("SELECT count(*) FROM silver.engine_telemetry WHERE \"_batch_id\" = 'GW-20260102T03'")
    assert n.fetchone() == (0,)
    # Bronze still holds what was delivered: the batch can be inspected and replayed later.
    assert p.bronze.rows > 0


# ---------------------------------------------------------------- DQ-19 type change
def test_dq19_type_change_blocks_before_bronze(faulted: Faulted, con: duckdb.DuckDBPyConnection) -> None:
    p = faulted.partition("GW-20260102T05")
    assert p.silver.status == "blocked"
    assert [(f.kind, f.column) for f in p.silver.schema_findings] == [("type_mismatch", T50)]
    assert p.incidents and p.incidents[0].severity == "critical"
    types = dict(
        con.execute("SELECT column_name, column_type FROM (DESCRIBE bronze.engine_telemetry)").fetchall()
    )
    assert types[T50] == "DOUBLE"
    n = con.execute("SELECT count(*) FROM bronze.engine_telemetry WHERE \"_batch_id\" = 'GW-20260102T05'")
    assert n.fetchone() == (0,)


# ---------------------------------------------------------------- DQ-06 unit switch
def test_dq06_unit_switch_quarantines_the_whole_window(faulted: Faulted) -> None:
    p = faulted.partition("GW-20260102T10")
    c = p.silver.counts
    assert c.rows_in > 0 and c.rows_valid == 0
    assert c.rows_quarantined == c.rows_in - c.rows_deduplicated
    assert _rules(p)[f"engine_telemetry.{T50}:range"] == c.rows_quarantined
    assert any(i.severity == "high" and i.rule.endswith(f"{T50}:range") for i in p.incidents)


# ---------------------------------------------------------------- DQ-08 duplicate delivery
def test_dq08_second_copy_is_deduplicated(faulted: Faulted) -> None:
    p = faulted.partition("GW-20260102T12")
    assert len(p.landed) == 2  # the original and the redelivery
    c = p.silver.counts
    assert c.rows_quarantined == 0 and c.rows_deduplicated >= c.rows_valid > 0
    assert p.incidents == []


# ---------------------------------------------------------------- DQ-09 outage and backlog
def test_dq09_outage_breaches_freshness_and_the_backlog_arrives(
    faulted: Faulted, con: duckdb.DuckDBPyConnection
) -> None:
    outage = [faulted.partition(f"GW-20260101T{h:02d}") for h in range(12, 18)]
    assert [p.silver.status for p in outage] == ["no_delivery"] * 6
    assert all(p.landed == [] and _breached(p, "rowCount") for p in outage)
    assert all(_breached(p, "latency") for p in outage[1:])  # the hour before is still fresh
    ages = [next(s.observed for s in p.sla if s.kind == "latency") for p in outage]
    assert ages == sorted(ages)  # staleness grows each hour
    backlog = faulted.partition("GW-20260101T18")
    assert backlog.silver.status == "succeeded" and not _breached(backlog, "latency")
    first = con.execute(
        "SELECT min(event_time) FROM silver.engine_telemetry WHERE \"_batch_id\" = 'GW-20260101T18'"
    ).fetchone()
    assert first is not None and first[0] < datetime(2026, 1, 1, 13)  # outage hours' rows came late
    no_delivery = store_rows(
        faulted.pipe.settings,
        "SELECT count(*) FROM pipeline_run WHERE status = 'no_delivery' AND object_name = 'engine_telemetry'",
    )
    assert no_delivery == [(6,)]


# ---------------------------------------------------------------- DQ-10 volume drop
def test_dq10_volume_drop_fails_the_row_count_and_loads_what_arrived(faulted: Faulted) -> None:
    p = faulted.partition("GW-20260102T07")
    normal = faulted.partition("GW-20260102T08").silver.counts.rows_in
    assert 0 < p.silver.counts.rows_in < normal / 2
    assert _breached(p, "rowCount") and p.silver.counts.rows_quarantined == 0
    assert p.silver.counts.rows_valid > 0


# ---------------------------------------------------------------- DQ-11 missing reference data
def test_dq11_missing_engine_quarantines_its_telemetry_by_foreign_key(
    faulted: Faulted, con: duckdb.DuckDBPyConnection
) -> None:
    reg = faulted.partition("REG-20260102")
    reg1 = faulted.partition("REG-20260101")
    assert reg.silver.counts.rows_in == reg1.silver.counts.rows_in - 1
    rows = con.execute(
        "SELECT DISTINCT engine_serial FROM quarantine.engine_telemetry "
        "WHERE list_contains(\"_failed_rules\", 'engine_telemetry.engine_serial:fk')"
    ).fetchall()
    assert len(rows) == 1  # one engine, every hour it reported that day
    fk_batches = con.execute(
        'SELECT DISTINCT "_batch_id" FROM quarantine.engine_telemetry '
        "WHERE list_contains(\"_failed_rules\", 'engine_telemetry.engine_serial:fk')"
    ).fetchall()
    assert fk_batches and all(b[0].startswith("GW-20260102") for b in fk_batches)


def test_dq11_after_the_registry_is_fixed_replay_releases_the_rows(
    faulted: Faulted, tmp_path: Path, cmapss_dir: Path
) -> None:
    """DQ-14 at pipeline level: rerun the registry partition, replay; rows reach silver once."""
    pipe = _copy(faulted, tmp_path, cmapss_dir)
    assert pipe.run_partition(REGISTRY, DAY2).silver.counts.rows_quarantined == 0
    with pipe.connect() as c:
        before = {b.batch_id: b.open_rows for b in quarantine_summary(c, TELEMETRY.name)}
        silver_before = c.execute("SELECT count(*) FROM silver.engine_telemetry").fetchone()
    results = replay_batches(pipe, TELEMETRY.name)
    assert {r.batch_id for r in results} == set(before)
    released = sum(r.counts.rows_valid for r in results)
    fk = [r for r in results if not any(rr.failed_rows for rr in r.rule_results if rr.severity == "error")]
    assert fk and released == sum(before[r.batch_id] for r in fk)
    assert all(r.counts.reconciled for r in results)
    with pipe.connect() as c:
        silver_after = c.execute("SELECT count(*) FROM silver.engine_telemetry").fetchone()
        dupes = c.execute(
            "SELECT count(*) FROM (SELECT engine_serial, cycle FROM silver.engine_telemetry "
            "GROUP BY ALL HAVING count(*) > 1)"
        ).fetchone()
    assert silver_before and silver_after and silver_after[0] == silver_before[0] + released
    kinds = store_rows(pipe.settings, "SELECT DISTINCT kind FROM pipeline_run ORDER BY 1")
    assert dupes == (0,) and ("replay",) in kinds
    # The unit-switch window still fails: only a contract change or a fixed resend clears it.
    again = {r.batch_id: r.counts.rows_quarantined for r in replay_batches(pipe, TELEMETRY.name)}
    assert again and all(n > 0 for n in again.values())


# ---------------------------------------------------------------- the demo: fix the contract, replay
def test_new_work_order_type_is_quarantined_then_replayed_after_a_contract_fix(
    faulted: Faulted, tmp_path: Path, cmapss_dir: Path
) -> None:
    p = faulted.partition("WOX-20260101")
    assert p.silver.counts.rows_quarantined > 0
    assert set(_rules(p)) == {"work_orders.work_order_type:enum"}

    contracts = tmp_path / "contracts"
    shutil.copytree(ROOT / "contracts", contracts, ignore=shutil.ignore_patterns("gold"))
    path = next(contracts.glob("work_orders*.yaml"))
    doc = yaml.safe_load(path.read_text())
    prop = next(x for x in doc["schema"][0]["properties"] if x["name"] == "work_order_type")
    prop["enum"].append({"value": "oil_analysis"})
    doc["version"] = "9.9.0"
    path.write_text(yaml.safe_dump(doc, sort_keys=False))
    assert load_contracts(contracts)["work_orders"].version == "9.9.0"

    pipe = _copy(faulted, tmp_path, cmapss_dir, contracts_dir=contracts)
    [res] = replay_batches(pipe, "work_orders", ["WOX-20260101"])
    assert res.contract_version == "9.9.0" and res.counts.rows_quarantined == 0
    assert res.counts.rows_valid + res.counts.rows_deduplicated == p.silver.counts.rows_quarantined
    [again] = replay_batches(pipe, "work_orders", ["WOX-20260101"])
    assert again.status == NOTHING_TO_REPLAY  # a repeat is a no-op
    with pipe.connect() as c:
        assert "WOX-20260101" not in {b.batch_id for b in quarantine_summary(c, "work_orders") if b.open_rows}


# ---------------------------------------------------------------- incidents and the run log
def test_every_partition_is_recorded_once_in_the_run_log(
    faulted: Faulted, con: duckdb.DuckDBPyConnection
) -> None:
    n = sum(len(d.partitions) for d in faulted.days)
    settings = faulted.pipe.settings
    assert store_rows(settings, "SELECT count(*), count(DISTINCT partition_key) FROM pipeline_run") == [
        (n, n)
    ]
    blocked = store_rows(
        settings, "SELECT partition_key FROM pipeline_run WHERE status = 'blocked' ORDER BY 1"
    )
    assert blocked == [("GW-20260102T03",), ("GW-20260102T05",)]


def test_incident_fingerprints_group_repeats_of_the_same_problem(faulted: Faulted) -> None:
    incidents = [i for d in faulted.days for p in d.partitions for i in p.incidents]
    by_fp: dict[str, set[tuple[str, str]]] = {}
    for i in incidents:
        by_fp.setdefault(i.fingerprint, set()).add((i.asset, i.rule))
    assert all(len(v) == 1 for v in by_fp.values())  # one fingerprint per (asset, rule)
    stale = [i for i in incidents if i.rule.endswith("latency") or "fresh" in i.rule]
    assert len({i.fingerprint for i in stale}) == 1 and len(stale) >= 5


# ---------------------------------------------------------------- DQ-07 stuck sensor (long window)
def test_dq07_stuck_sensor_is_quarantined_from_the_thirtieth_repeat(tmp_path: Path, cmapss_dir: Path) -> None:
    fault = faults.parse("dq07-stuck-sensor@2026-01-01T00", START)
    pipe = make_pipeline(tmp_path, cmapss_dir, days=7, faults=[fault])
    pipe.run_days(START, 7)
    engine = pipe.faults[0].engine
    with pipe.connect() as c:
        stuck = c.execute(
            "SELECT engine_serial, count(*) FROM quarantine.engine_telemetry "
            f"WHERE list_contains(\"_failed_rules\", 'tel_stuck_sensor[{STUCK_COLUMN}]') GROUP BY 1"
        ).fetchall()
        published = c.execute(
            f"SELECT count(*) FROM silver.engine_telemetry WHERE engine_serial = $e AND {STUCK_COLUMN} = $v",
            {"e": engine, "v": pipe.faults[0].value},
        ).fetchone()
    assert [s[0] for s in stuck] == [engine] and stuck[0][1] > 0
    assert published is not None and published[0] <= 29  # the first 29 repeats are not yet "stuck"


# ---------------------------------------------------------------- DQ-16, DQ-17, DQ-18 (Stage 8)
def test_dq16_dq17_dq18_each_quarantine_only_their_rows(tmp_path: Path, cmapss_dir: Path) -> None:
    """Cycle reset (monotonic rule), late beyond the 6 h window (late rule) and a single T50 spike
    (rate of change, which needs 20 earlier cycles, hence day 5). Each names its engine."""
    chosen = (
        "dq16-cycle-reset@2026-01-02T04",
        "dq17-late-beyond-window@2026-01-02T08",
        "dq18-t50-spike@2026-01-05T14",
    )
    pipe = make_pipeline(tmp_path, cmapss_dir, days=5, faults=[faults.parse(f, START) for f in chosen])
    days = pipe.run_days(START, 5)
    engines = {f.id: f.engine for f in pipe.faults}
    assert all(engines.values())
    with pipe.connect() as c:
        rows = c.execute(
            "SELECT engine_serial, _batch_id, _failed_rules FROM quarantine.engine_telemetry ORDER BY _batch_id"
        ).fetchall()
    assert rows == [
        (engines["dq16-cycle-reset"], "GW-20260102T04", ["tel_cycle_monotonic"]),
        (engines["dq17-late-beyond-window"], "GW-20260102T08", ["tel_late_arrival"]),
        (engines["dq18-t50-spike"], "GW-20260105T14", ["tel_t50_spike"]),
    ]
    raised = {i.rule for d in days for p in d.partitions for i in p.incidents}
    assert {"tel_cycle_monotonic", "tel_late_arrival", "tel_t50_spike"} <= raised


# ---------------------------------------------------------------- Anomalies (Stage 9, FR-16)
def _anomalies(faulted: Faulted) -> dict[str, list[tuple[str, bool]]]:
    rows = store_rows(
        faulted.pipe.settings,
        "SELECT r.partition_key, c.check_key, c.passed FROM check_result c JOIN pipeline_run r ON r.id = c.run_id "
        "WHERE c.check_kind = 'anomaly' AND r.object_name = 'engine_telemetry' ORDER BY r.id, c.id",
    )
    out: dict[str, list[tuple[str, bool]]] = {}
    for batch, key, passed in rows:
        out.setdefault(batch, []).append((key, bool(passed)))
    return out


def test_dq10_and_dq06_raise_anomalies_through_the_pipeline(faulted: Faulted) -> None:
    """T-MON-003 end to end: the volume drop flags `rows_distinct` and the unit switch flags the T50 mean,
    each opening one medium incident; the rows themselves are routed by the contract as before."""
    found = _anomalies(faulted)
    assert ("anomaly:rows_distinct", False) in found["GW-20260102T07"]
    assert (f"anomaly:mean:{T50}", False) in found["GW-20260102T10"]
    incidents = dict(
        store_rows(
            faulted.pipe.settings,
            "SELECT rule_key, severity FROM incident WHERE rule_key IN (:a, :b)",
            {"a": "anomaly:rows_distinct", "b": f"anomaly:mean:{T50}"},
        )
    )
    assert incidents == {"anomaly:rows_distinct": "medium", f"anomaly:mean:{T50}": "medium"}
    assert faulted.partition("GW-20260102T10").silver.counts.rows_quarantined > 0  # the contract still acts
    # Neither the blocked type change (DQ-19, T05) nor the deduplicated redelivery (DQ-08, T12) is volume noise.
    assert "GW-20260102T05" not in found
    assert ("anomaly:rows_distinct", False) not in found.get("GW-20260102T12", [])


def test_no_anomaly_is_judged_on_the_first_hours(faulted: Faulted) -> None:
    """T-MON-004 end to end: the first 14 delivering hours build the baseline only."""
    found = _anomalies(faulted)
    assert not [b for b in found if b < "GW-20260101T14"]
