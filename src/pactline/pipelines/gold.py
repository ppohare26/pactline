"""Build the gold star schema with dbt (FR-14).

`build()` runs `dbt build` (seeds, models and every dbt test) in a subprocess against the
warehouse configured in settings. Dagster runs the same project through dagster-dbt,
which also turns each model into an asset for lineage (`pipelines.definitions`).
"""

from __future__ import annotations

import json
import logging
import os
import subprocess  # nosec B404
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from pactline.config import Settings, get_settings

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


def parse(settings: Settings | None = None) -> Path:
    """Write target/manifest.json (needed by dagster-dbt to know the models)."""
    settings = settings or get_settings()
    _run(settings, ["parse"])
    return Path(settings.dbt_project_dir).resolve() / "target" / "manifest.json"
