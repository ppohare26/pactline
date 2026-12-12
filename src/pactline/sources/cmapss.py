"""NASA C-MAPSS turbofan files: download with checksum verification, and load into DuckDB in the
shape of the `engine_telemetry` contract.

Citation: A. Saxena and K. Goebel (2008). Turbofan Engine Degradation Simulation Data Set. NASA
Prognostics Data Repository, NASA Ames Research Center, Moffett Field, CA.

`load_telemetry` puts the files on a fixed, simple schedule for profiling and engine tests. The
realistic feed (flight schedules, lateness, duplicate deliveries) is the gateway simulator in
`pactline.sources.simulation`.
"""

from __future__ import annotations

import hashlib
import shutil
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

import duckdb

from pactline.engine.sql import q

ARCHIVE_URL = "https://data.nasa.gov/docs/legacy/CMAPSSData.zip"
ARCHIVE_SHA256 = "74bef434a34db25c7bf72e668ea4cd52afe5f2cf8e44367c55a82bfd91a5a34f"
SUBSETS = ("FD001", "FD002", "FD003", "FD004")

SENSOR_COLUMNS = (
    "t2_fan_inlet_temp_r",
    "t24_lpc_outlet_temp_r",
    "t30_hpc_outlet_temp_r",
    "t50_lpt_outlet_temp_r",
    "p2_fan_inlet_pressure_psia",
    "p15_bypass_duct_pressure_psia",
    "p30_hpc_outlet_pressure_psia",
    "nf_fan_speed_rpm",
    "nc_core_speed_rpm",
    "epr_engine_pressure_ratio",
    "ps30_hpc_static_pressure_psia",
    "phi_fuel_flow_ratio",
    "nrf_corrected_fan_speed_rpm",
    "nrc_corrected_core_speed_rpm",
    "bpr_bypass_ratio",
    "farb_burner_fuel_air_ratio",
    "htbleed_bleed_enthalpy",
    "nf_dmd_demanded_fan_speed_rpm",
    "pcnfr_dmd_demanded_corrected_fan_speed",
    "w31_hpt_coolant_bleed_lbms",
    "w32_lpt_coolant_bleed_lbms",
)
RAW_COLUMNS = ("unit", "cycle", "op_setting_1", "op_setting_2", "op_setting_3", *SENSOR_COLUMNS)

# Altitude (op_setting_1, thousands of feet) -> regime label used by the contract.
REGIME_SQL = (
    "CASE round(op_setting_1) WHEN 0 THEN 'sea_level' WHEN 10 THEN 'alt_10k' WHEN 20 THEN 'alt_20k' "
    "WHEN 25 THEN 'alt_25k' WHEN 35 THEN 'alt_35k' WHEN 42 THEN 'alt_42k' END"
)


class ChecksumError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _fetch(url: str, target: Path, attempts: int, backoff_s: float) -> None:
    """Download to a temporary file and rename, retrying transient network errors with
    exponential backoff. A failed attempt never leaves a partial archive behind."""
    if not url.startswith("https://"):  # only https, so urlopen below cannot open file: URLs
        raise ValueError("only https downloads are allowed")
    partial = target.with_suffix(".part")
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(url, timeout=60) as resp, partial.open("wb") as out:  # noqa: S310  # nosec B310
                shutil.copyfileobj(resp, out)
            partial.replace(target)
            return
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            partial.unlink(missing_ok=True)
            if attempt == attempts:
                raise RuntimeError(f"download failed after {attempts} attempts: {exc}") from exc
            time.sleep(backoff_s * 2 ** (attempt - 1))


def download(
    dest_dir: Path,
    url: str = ARCHIVE_URL,
    expected_sha256: str = ARCHIVE_SHA256,
    attempts: int = 4,
    backoff_s: float = 2.0,
) -> Path:
    """Download and unpack the archive into `dest_dir`; refuse it if the checksum differs."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    archive = dest_dir / "CMAPSSData.zip"
    if not archive.exists():
        _fetch(url, archive, attempts, backoff_s)
    actual = sha256_file(archive)
    if actual != expected_sha256:
        archive.unlink()
        raise ChecksumError(f"checksum mismatch for {url}: expected {expected_sha256}, got {actual}")
    with zipfile.ZipFile(archive) as zf:
        for name in zf.namelist():
            if name.endswith(".txt") and "/" not in name and ".." not in name:
                zf.extract(name, dest_dir)
    return dest_dir


def raw_select_sql(data_dir: Path, subsets: tuple[str, ...] = SUBSETS, split: str = "train") -> str:
    """SELECT over the raw space-separated files: `engine_serial`, `fd` and the named raw columns."""
    if split not in {"train", "test"}:
        raise ValueError("split must be 'train' or 'test'")
    raw_types = (
        "{" + ", ".join(f"'c{i:02d}': 'DOUBLE'" for i in range(26)) + ", 'c26': 'VARCHAR', 'c27': 'VARCHAR'}"
    )
    named = ", ".join(f"c{i:02d} AS {n}" for i, n in enumerate(RAW_COLUMNS))
    selects = []
    for fd in subsets:
        if fd not in SUBSETS:
            raise ValueError(f"unknown subset {fd!r}")
        path = (data_dir / f"{split}_{fd}.txt").as_posix().replace("'", "''")
        selects.append(
            f"SELECT '{fd}' AS fd, {named} FROM read_csv('{path}', delim=' ', header=false, columns={raw_types})"
        )
    return (
        "SELECT 'ESN-' || fd || '-' || lpad(CAST(CAST(unit AS INTEGER) AS VARCHAR), 3, '0') AS engine_serial, * "
        f"FROM ({' UNION ALL '.join(selects)})"
    )


def load_telemetry(
    con: duckdb.DuckDBPyConnection,
    data_dir: Path,
    table: str = "cmapss_telemetry",
    subsets: tuple[str, ...] = SUBSETS,
    split: str = "train",
    start: datetime = datetime(2026, 1, 1),
    cycle_hours: int = 8,
) -> int:
    """Create `table` with the engine_telemetry contract columns from the raw files, on a fixed
    simple schedule (`cycle_hours` apart). Returns rows. The gateway simulator is in
    `pactline.sources.simulation`."""
    sensors = ", ".join(SENSOR_COLUMNS)
    con.execute(
        f"""CREATE OR REPLACE TABLE {q(table)} AS
        WITH raw AS ({raw_select_sql(data_dir, subsets, split)})
        SELECT engine_serial,
               CAST(cycle AS INTEGER) AS cycle,
               $start + to_hours(CAST(cycle AS BIGINT) * $h) AS event_time,
               'GW-' || strftime($start + to_hours(CAST(cycle AS BIGINT) * $h), '%Y%m%dT%H') AS gateway_batch_id,
               $start + to_hours(CAST(cycle AS BIGINT) * $h) + INTERVAL 5 MINUTE AS gateway_received_at,
               op_setting_1, op_setting_2, op_setting_3, {REGIME_SQL} AS operating_regime, {sensors}
        FROM raw""",
        {"start": start, "h": cycle_hours},
    )
    row = con.execute(f"SELECT count(*) FROM {q(table)}").fetchone()
    return int(row[0]) if row else 0


def load_registry(con: duckdb.DuckDBPyConnection, telemetry_table: str, snapshot: str = "2026-01-01") -> None:
    """Populate silver.asset_registry with one row per engine (enough for the FK rule)."""
    con.execute("CREATE SCHEMA IF NOT EXISTS silver")
    con.execute(
        f"""CREATE OR REPLACE TABLE silver.asset_registry AS
        SELECT DISTINCT engine_serial, CAST($d AS DATE) AS snapshot_date FROM {q(telemetry_table)}""",
        {"d": snapshot},
    )


if __name__ == "__main__":  # pragma: no cover - `make data`
    import sys

    target = Path(sys.argv[1] if len(sys.argv) > 1 else "data/landing/cmapss")
    download(target)
    print(f"C-MAPSS files verified and unpacked in {target}")
