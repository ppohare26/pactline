"""Build the gold star schema with dbt (FR-14).

`build()` runs `dbt build` (seeds, models and every dbt test) in a subprocess against the
warehouse configured in settings. Dagster runs the same project through dagster-dbt,
which also turns each model into an asset for lineage (`pipelines.definitions`).

`check_contracts()` enforces the consumer-side contracts in `contracts/gold/` (Stage 5). Gold is
rebuilt, never loaded row by row, so a violation fails the check instead of quarantining rows:
each table is copied out and checked by the engine in a throwaway in-memory database.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess  # nosec B404
import sys
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import duckdb

from pactline.config import Settings, get_settings
from pactline.contracts.loader import GOLD_CONTRACTS, load_contracts
from pactline.engine.runner import Engine, RunResult
from pactline.engine.sql import qualified
from pactline.monitoring.signals import IncidentCandidate
from pactline.store.runs import record_run

log = logging.getLogger(__name__)


class GoldBuildError(RuntimeError):
    pass


@dataclass
class GoldResult:
    success: bool
    statuses: dict[str, str] = field(default_factory=dict)  # node -> success/pass/fail/error

    @property
    def failures(self) -> dict[str, str]:
        return {k: v for k, v in self.statuses.items() if v not in {"success", "pass"}}


@contextmanager
def dbt_env(settings: Settings) -> Iterator[dict[str, str]]:
    """Environment dbt needs: absolute warehouse path, profile dir, no anonymous telemetry."""
    env = {
        "PACTLINE_WAREHOUSE_PATH": str(Path(settings.warehouse_path).resolve()),
        "PACTLINE_DUCKDB_MEMORY_LIMIT": settings.duckdb_memory_limit,
        "DBT_PROFILES_DIR": str(Path(settings.dbt_project_dir).resolve()),
        "DBT_SEND_ANONYMOUS_USAGE_STATS": "false",
        "DO_NOT_TRACK": "1",
    }
    saved = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        yield env
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _dbt_executable() -> str:
    exe = Path(sys.executable).parent / "dbt"
    if not exe.exists():  # pragma: no cover - dbt-core is a dependency
        raise GoldBuildError(f"dbt not found next to {sys.executable}")
    return str(exe)


def _run(settings: Settings, args: list[str]) -> GoldResult:
    """Run dbt in a subprocess, so the warehouse file is released as soon as dbt exits (an
    in-process dbt adapter keeps its DuckDB handle open)."""
    project = Path(settings.dbt_project_dir).resolve()
    cmd = [_dbt_executable(), *args, "--project-dir", str(project), "--profiles-dir", str(project)]
    # dbt runs from this venv with an argument list and no shell; nothing in cmd comes from users.
    with dbt_env(settings):
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, env=dict(os.environ))  # noqa: S603  # nosec B603
    results_file = project / "target" / "run_results.json"
    statuses: dict[str, str] = {}
    if args[0] != "parse" and results_file.exists():
        for r in json.loads(results_file.read_text()).get("results", []):
            statuses[str(r["unique_id"])] = str(r["status"])
    if proc.returncode not in (0, 1):  # 1 = ran, some node failed; 2 = could not run
        tail = (proc.stdout + proc.stderr)[-2000:]
        raise GoldBuildError(f"dbt {args[0]} failed to run (exit {proc.returncode}):\n{tail}")
    if proc.returncode == 1 and not statuses:
        raise GoldBuildError(f"dbt {args[0]} failed:\n{(proc.stdout + proc.stderr)[-2000:]}")
    return GoldResult(proc.returncode == 0, statuses)


def build(settings: Settings | None = None) -> GoldResult:
    """Create any missing silver/quarantine tables (dbt sources must exist), then `dbt build`."""
    from pactline.pipelines.core import Pipeline

    settings = settings or get_settings()
    Pipeline(settings).ensure_tables()
    result = _run(settings, ["build"])
    log.info(
        "gold built",
        extra={"success": result.success, "nodes": len(result.statuses), "failures": result.failures},
    )
    return result


def run_models(settings: Settings) -> GoldResult:
    """`dbt run`: build the models without their tests. Only the RUL experiment's
    no-enforcement arm uses it (FR-25), to see what gold looks like with nothing checking."""
    from pactline.pipelines.core import Pipeline

    Pipeline(settings).ensure_tables()
    return _run(settings, ["run"])


def parse(settings: Settings | None = None) -> Path:
    """Write target/manifest.json (needed by dagster-dbt to know the models)."""
    settings = settings or get_settings()
    _run(settings, ["parse"])
    return Path(settings.dbt_project_dir).resolve() / "target" / "manifest.json"


def gold_passed(result: RunResult) -> bool:
    """A gold table passes when no row breaks its contract. Unlike a source batch, an exact
    duplicate row is a violation too: it breaks the table's grain."""
    return not result.has_violations and result.counts.rows_deduplicated == 0


def gold_contracts_dir(settings: Settings) -> Path:
    return Path(settings.contracts_dir) / GOLD_CONTRACTS


def check_contracts(settings: Settings | None = None) -> list[RunResult]:
    """Check every gold table that has a consumer contract. Results are recorded in `ops` (kind
    `gold_check`) and violations open or update incidents. Nothing in gold changes."""
    settings = settings or get_settings()
    folder = gold_contracts_dir(settings)
    contracts = load_contracts(folder) if folder.is_dir() else {}
    results: list[RunResult] = []
    with duckdb.connect(str(settings.warehouse_path)) as con, tempfile.TemporaryDirectory() as tmp:
        for name, contract in sorted(contracts.items()):
            snapshot = Path(tmp) / f"{name}.parquet"
            con.execute(f"COPY (SELECT * FROM {qualified('gold', name)}) TO '{snapshot}' (FORMAT parquet)")
            with duckdb.connect() as mem:
                mem.execute(f"CREATE TABLE gold_in AS SELECT * FROM read_parquet('{snapshot}')")
                result = Engine(mem).run(
                    contract, "gold_in", object_name=name, batch_id=f"GOLD-{name}", run_id=uuid.uuid4().hex
                )
            extra = []
            if result.counts.rows_deduplicated:
                extra.append(
                    IncidentCandidate(
                        f"gold/{name}", f"{name}:duplicate_rows", "high", result.batch_id, result.run_id,
                        f"{result.counts.rows_deduplicated} exact duplicate rows break the table's grain",
                    )
                )  # fmt: skip
            record_run(settings, result, "gold_check", asset=f"gold/{name}", extra=extra)
            results.append(result)
            log.info(
                "gold contract checked",
                extra={
                    "table": name,
                    "contract_version": contract.version,
                    "violating_rows": result.counts.rows_quarantined,
                    "passed": gold_passed(result),
                },
            )
    refresh_lineage(settings)
    return results


def refresh_lineage(settings: Settings) -> int | None:
    """Store the asset graph's edges (FR-18). Lineage is metadata: a failure is logged, not raised."""
    from pactline.store import lineage
    from pactline.store.db import session

    try:
        edges = lineage.graph_edges(settings)
        with session(settings) as s:
            n = lineage.replace_edges(s, edges)
    except Exception:
        log.warning("lineage refresh failed", exc_info=True)
        return None
    log.info("lineage refreshed", extra={"edges": n})
    return n
