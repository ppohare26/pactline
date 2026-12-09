"""NFR-03 / NFR-04 benchmark: enforce the telemetry contract on ~5M rows.

Rows are scaled from the real C-MAPSS training files (data-sources.md §5): each engine trajectory
is replicated under new serials with small seeded noise, so value distributions, regimes and
sequence behaviour stay realistic. The benchmark contract is the shipped one with the serial
pattern widened to allow the extra serials; every rule is evaluated.

Usage: uv run python benchmarks/bench_engine.py [--rows 5000000] [--memory-limit 1.5GB] [--data DIR]
Prints one JSON object; nothing is written to the repository.
"""

from __future__ import annotations

import argparse
import copy
import json
import platform
import resource
import sys
import tempfile
import time
from pathlib import Path

import duckdb
import yaml

from pactline.contracts.loader import known_objects, validate_document
from pactline.engine.runner import Engine
from pactline.sources import cmapss

ROOT = Path(__file__).resolve().parent.parent


def benchmark_contract():  # type: ignore[no-untyped-def]
    tel = yaml.safe_load((ROOT / "contracts/engine_telemetry.odcs.yaml").read_text())
    reg = yaml.safe_load((ROOT / "contracts/asset_registry.odcs.yaml").read_text())
    doc = copy.deepcopy(tel)
    serial = next(p for p in doc["schema"][0]["properties"] if p["name"] == "engine_serial")
    serial["logicalTypeOptions"]["pattern"] = "^ESN-FD00[1-4]-[0-9]{3,6}$"
    report = validate_document(doc, "benchmark", known_objects([doc, reg]))
    assert report.contract is not None, report.problems
    return report.contract


def build(con: duckdb.DuckDBPyConnection, data: Path, rows: int, seed: float) -> int:
    base = cmapss.load_telemetry(con, data, table="base")
    copies = -(-rows // base)
    con.execute("SELECT setseed($s)", {"s": seed})
    sensors = ", ".join(f"{c} + (random() - 0.5) * 0.001 AS {c}" for c in cmapss.SENSOR_COLUMNS)
    con.execute(
        f"""CREATE TABLE batch AS SELECT * FROM (
          SELECT regexp_replace(engine_serial, '-([0-9]{{3}})$',
                                '-' || lpad(CAST(k AS VARCHAR), 3, '0') || '\\1') AS engine_serial,
                 cycle, event_time, gateway_batch_id, gateway_received_at, op_setting_1, op_setting_2, op_setting_3,
                 operating_regime, {sensors}
          FROM base, range($copies) r(k)) LIMIT $rows""",
        {"copies": copies, "rows": rows},
    )
    con.execute("CREATE SCHEMA silver")
    con.execute("CREATE TABLE silver.asset_registry AS SELECT DISTINCT engine_serial FROM batch")
    con.execute("DROP TABLE base")
    n = con.execute("SELECT count(*) FROM batch").fetchone()
    return int(n[0]) if n else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", type=int, default=5_000_000)
    ap.add_argument("--memory-limit", default="1.5GB")
    ap.add_argument("--data", type=Path, default=ROOT / "data/landing/cmapss")
    args = ap.parse_args()
    if not (args.data / "train_FD001.txt").exists():
        print(f"C-MAPSS files not found in {args.data}; run `make data` first", file=sys.stderr)
        return 2
    contract = benchmark_contract()
    with tempfile.TemporaryDirectory(prefix="pactline-bench-") as tmp:
        con = duckdb.connect(str(Path(tmp) / "bench.duckdb"))
        con.execute(f"SET memory_limit = '{args.memory_limit}'")
        con.execute(f"SET temp_directory = '{Path(tmp).as_posix()}/spill'")
        t0 = time.perf_counter()
        n = build(con, args.data, args.rows, 0.42)
        t_build = time.perf_counter() - t0
        result = Engine(con).run(contract, "batch", batch_id="bench")
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        peak_bytes = rss if sys.platform == "darwin" else rss * 1024
        failing = {r.key: r.failed_rows for r in result.rule_results if r.failed_rows}
        con.close()
    print(json.dumps({
        "rows": n,
        "engine_seconds": round(result.duration_s, 2),
        "phase_seconds": result.phase_seconds,
        "build_seconds": round(t_build, 2),
        "memory_limit": args.memory_limit,
        "peak_rss_gib": round(peak_bytes / 2**30, 2),
        "status": result.status,
        "counts": result.counts.__dict__,
        "reconciled": result.counts.reconciled,
        "failing_rules": failing,
        "rules_evaluated": len(result.rule_results),
        "duckdb": duckdb.__version__,
        "python": platform.python_version(),
        "machine": f"{platform.system()} {platform.machine()}",
    }, indent=1))  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
