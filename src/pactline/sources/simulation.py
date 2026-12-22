"""Seeded fleet simulation: the telemetry gateway, the asset registry and work orders.

All three synthetic sources come from one *fleet plan* computed from the C-MAPSS trajectories
(data-sources §2-§3). Everything is computed in DuckDB SQL from md5-based uniforms, `u(tag)`, so
the same seed gives the same output on every machine and run (T-PIPE-010) and nothing depends on
Python's random state, thread scheduling or row order.

Fleet plan (one row per engine; all organisations, bases and serials are fictional):

* `k` flights per day, 2-6. Trajectory of `n` cycles lasts `n / k` days.
* First flight `s` days after go-live, uniform in `[-n/k, days)`. Engines that started before
  go-live are already mid-life on day one, so the number of engines flying stays roughly constant
  over the window (a stationary fleet) instead of ramping up and down.
* Flight `c` ends at `t0 + (c - 1 + 0.4 u) * 24h / k`: strictly increasing event times.
* Gateway arrival = event time + delay: usually minutes (capped at 40), sometimes 1-5 h late
  (`late_rate`), still inside the contract's 6 h lateness window (DQ-17, within).
* Batch = every row received in one UTC hour, in a shuffled (deterministic) order. Some hours are
  delivered twice (`duplicate_batch_rate`, DQ-08). Only hours inside the window are delivered.

Registry: every engine in every daily snapshot; status in_shop -> in_service -> removed; a few
seeded base transfers (SCD type 2 input). Work orders: routine inspections every 60 cycles,
borescope inspections late in life, rare sensor and module replacements, and an engine removal at
the end of the trajectory; each work order emits change records (open, in_progress,
closed/cancelled) that appear in the daily extract of their `updated_at` date.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from pathlib import Path

import duckdb

from pactline.sources.cmapss import REGIME_SQL, SENSOR_COLUMNS, SUBSETS, raw_select_sql

BASES = ("BASE-DSRT", "BASE-NRTH", "BASE-CSTL")
MODELS = {"FD001": "TF-200A", "FD002": "TF-200A", "FD003": "TF-200B", "FD004": "TF-200B"}


@dataclass(frozen=True)
class SimConfig:
    seed: int = 7
    start: date = date(2026, 1, 1)
    days: int = 60
    late_rate: float = 0.004
    duplicate_batch_rate: float = 0.01
    transfer_rate: float = 0.08
    split: str = "train"
    subsets: tuple[str, ...] = SUBSETS

    def __post_init__(self) -> None:
        if not 1 <= self.days <= 366:
            raise ValueError("days must be between 1 and 366")
        for rate in (self.late_rate, self.duplicate_batch_rate, self.transfer_rate):
            if not 0.0 <= rate <= 1.0:
                raise ValueError("rates must be between 0 and 1")

    @property
    def go_live(self) -> datetime:
        return datetime(self.start.year, self.start.month, self.start.day)

    @property
    def end(self) -> datetime:
        return self.go_live + timedelta(days=self.days)

    def hours(self) -> list[datetime]:
        return [self.go_live + timedelta(hours=h) for h in range(self.days * 24)]

    def dates(self) -> list[date]:
        return [self.start + timedelta(days=d) for d in range(self.days)]


def batch_id(hour: datetime) -> str:
    return f"GW-{hour:%Y%m%dT%H}"


def _uniform_macro(seed: int) -> str:
    # 48 bits of md5 -> [0, 1). md5 is used as a portable hash, not for security.
    return (
        "CREATE OR REPLACE MACRO u(tag) AS "
        f"CAST(('0x' || substr(md5('{int(seed)}:' || tag), 1, 12)) AS BIGINT) / 281474976710656.0"
    )


class Simulation:
    """Holds the plan in a private in-memory DuckDB. Thread-safe for reads via a lock."""

    def __init__(self, cmapss_dir: Path, config: SimConfig) -> None:
        self.config = config
        self._lock = threading.Lock()
        self.con = duckdb.connect()
        self.con.execute("SET threads = 1")  # deterministic COPY output, small memory
        self.con.execute(_uniform_macro(config.seed))
        self._build(cmapss_dir)

    def _build(self, cmapss_dir: Path) -> None:
        c, con = self.config, self.con
        params = {"go_live": c.go_live, "days": c.days}
        con.execute(
            f"CREATE TABLE raw AS SELECT * EXCLUDE (unit, cycle), CAST(cycle AS INTEGER) AS cycle "
            f"FROM ({raw_select_sql(cmapss_dir, c.subsets, c.split)})"
        )
        bases = ", ".join(f"'{b}'" for b in BASES)
        models = " ".join(f"WHEN '{fd}' THEN '{m}'" for fd, m in MODELS.items())
        con.execute(
            f"""CREATE TABLE engines AS
            WITH e AS (
              SELECT engine_serial, any_value(fd) AS fd, max(cycle) AS n_cycles,
                     2 + CAST(floor(u('k:' || engine_serial) * 5) AS INTEGER) AS k
              FROM raw GROUP BY engine_serial
            ), s AS (
              SELECT *, n_cycles / k AS life_days,
                     -(n_cycles / k) + u('s:' || engine_serial) * ($days + n_cycles / k) AS s_days,
                     CAST(floor(u('b:' || engine_serial) * 3) AS INTEGER) AS b_idx
              FROM e
            )
            SELECT engine_serial, fd, n_cycles, k, life_days, s_days,
                   CAST(round(s_days * 86400) AS BIGINT) AS t0_sec,
                   [{bases}][b_idx + 1] AS base_code,
                   CASE fd {models} END AS engine_model,
                   DATE '2015-01-01' + CAST(floor(u('i:' || engine_serial) * 3650) AS INTEGER) AS install_date,
                   CASE WHEN u('tr:' || engine_serial) < {c.transfer_rate}
                         AND least($days, s_days + life_days) - greatest(0, s_days) >= 1
                        THEN CAST(floor(greatest(0, s_days) + u('trd:' || engine_serial)
                             * (least($days, s_days + life_days) - greatest(0, s_days))) AS INTEGER)
                   END AS transfer_day,
                   [{bases}][((b_idx + 1 + CAST(floor(u('trb:' || engine_serial) * 2) AS INTEGER)) % 3) + 1]
                     AS transfer_base
            FROM s""",
            {"days": c.days},
        )
        con.execute(
            f"""CREATE TABLE schedule AS
            WITH t AS (
              SELECT r.engine_serial, r.cycle, e.k, e.n_cycles,
                     $go_live + to_seconds(CAST(floor(e.t0_sec + ((r.cycle - 1)
                       + 0.4 * u('j:' || r.engine_serial || ':' || r.cycle)) * 86400.0 / e.k) AS BIGINT))
                       AS event_time,
                     CASE WHEN u('late:' || r.engine_serial || ':' || r.cycle) < {c.late_rate}
                          THEN 3600 + CAST(floor(u('lated:' || r.engine_serial || ':' || r.cycle) * 14400) AS BIGINT)
                          ELSE least(2400, CAST(floor(-ln(1 - u('d:' || r.engine_serial || ':' || r.cycle)) * 360)
                                AS BIGINT))
                     END AS delay_s
              FROM raw r JOIN engines e USING (engine_serial)
            )
            SELECT engine_serial, cycle, n_cycles, event_time,
                   event_time + to_seconds(delay_s) AS received_at,
                   date_trunc('hour', event_time + to_seconds(delay_s)) AS batch_hour
            FROM t""",
            {"go_live": c.go_live},
        )
        con.execute(
            "CREATE TABLE feed AS SELECT * FROM schedule "
            "WHERE received_at >= $go_live AND received_at < $go_live + to_days($days)",
            params,
        )
        self._build_work_orders()

    def _build_work_orders(self) -> None:
        c, con = self.config, self.con
        con.execute(
            """CREATE TABLE wo AS
            WITH cand AS (
              SELECT s.engine_serial, s.cycle, s.n_cycles, s.event_time, e.base_code, e.transfer_day,
                     e.transfer_base, e.engine_serial || ':' || s.cycle AS tag,
                     CASE
                       WHEN s.cycle = s.n_cycles THEN 'engine_removal'
                       WHEN (s.cycle + CAST(floor(u('ro:' || s.engine_serial) * 60) AS INTEGER)) % 60 = 0
                         THEN 'routine_inspection'
                       WHEN s.cycle > 0.7 * s.n_cycles AND u('bs:' || s.engine_serial || ':' || s.cycle) < 0.02
                         THEN 'borescope_inspection'
                       WHEN u('mr:' || s.engine_serial || ':' || s.cycle) < 0.0007 THEN 'module_replacement'
                       WHEN u('sr:' || s.engine_serial || ':' || s.cycle) < 0.003 THEN 'sensor_replacement'
                     END AS work_order_type
              FROM schedule s JOIN engines e USING (engine_serial)
            ), w AS (
              SELECT *,
                     event_time + to_seconds(1800 + CAST(floor(u('op:' || tag) * 3600) AS BIGINT)) AS opened_at,
                     CASE work_order_type
                       WHEN 'routine_inspection' THEN 2 + u('lh:' || tag) * 6
                       WHEN 'borescope_inspection' THEN 4 + u('lh:' || tag) * 12
                       WHEN 'sensor_replacement' THEN 1 + u('lh:' || tag) * 3
                       WHEN 'module_replacement' THEN 40 + u('lh:' || tag) * 160
                       ELSE 80 + u('lh:' || tag) * 320
                     END AS hours,
                     CASE work_order_type
                       WHEN 'routine_inspection' THEN 'low'
                       WHEN 'borescope_inspection' THEN CASE WHEN cycle > 0.9 * n_cycles THEN 'high' ELSE 'medium' END
                       WHEN 'sensor_replacement' THEN 'medium'
                       WHEN 'module_replacement' THEN 'high'
                       ELSE CASE WHEN u('aog:' || tag) < 0.3 THEN 'aog' ELSE 'high' END
                     END AS priority,
                     u('cx:' || tag) < 0.03 AND work_order_type <> 'engine_removal' AS cancelled,
                     u('lnull:' || tag) < 0.05 AS labor_missing
              FROM cand WHERE work_order_type IS NOT NULL
            )
            SELECT 'WO-' || lpad(CAST(row_number() OVER (ORDER BY opened_at, engine_serial, work_order_type)
                     AS VARCHAR), 8, '0') AS work_order_id,
                   engine_serial,
                   CASE WHEN transfer_day IS NOT NULL
                         AND CAST(opened_at AS DATE) >= $start + transfer_day THEN transfer_base
                        ELSE base_code END AS base_code,
                   work_order_type, priority, cycle AS engine_cycle_at_open, opened_at,
                   opened_at + to_seconds(7200 + CAST(floor(u('ip:' || tag) * 79200) AS BIGINT)) AS started_at,
                   cancelled,
                   CASE WHEN labor_missing THEN NULL ELSE round(hours, 1) END AS labor_hours,
                   hours
            FROM w""",
            {"start": c.start},
        )
        con.execute(
            """CREATE TABLE wo_changes AS
            SELECT work_order_id, engine_serial, base_code, work_order_type, priority, 'open' AS status,
                   engine_cycle_at_open, opened_at, CAST(NULL AS TIMESTAMP) AS closed_at, labor_hours,
                   opened_at AS updated_at FROM wo
            UNION ALL
            SELECT work_order_id, engine_serial, base_code, work_order_type, priority, 'in_progress',
                   engine_cycle_at_open, opened_at, NULL, labor_hours, started_at FROM wo
            UNION ALL
            SELECT work_order_id, engine_serial, base_code, work_order_type, priority,
                   CASE WHEN cancelled THEN 'cancelled' ELSE 'closed' END, engine_cycle_at_open, opened_at,
                   CASE WHEN cancelled THEN NULL
                        ELSE started_at + to_seconds(CAST(round(hours * 5400) AS BIGINT)) END,
                   labor_hours,
                   CASE WHEN cancelled THEN started_at + INTERVAL 1 HOUR
                        ELSE started_at + to_seconds(CAST(round(hours * 5400) AS BIGINT)) END
            FROM wo"""
        )

    # ------------------------------------------------------------------ queries for one partition
    def telemetry_sql(self, backlog: bool = False, all_hours: bool = False) -> str:
        """Rows received in hour `$hour`. With `backlog`, also every row the gateway held back since
        `$from` (an outage, DQ-09): it delivers them in `$hour`, received on reconnection. With
        `all_hours`, every row of the window with its own batch id (no parameters; for studies)."""
        sensors = ", ".join(f"r.{s}" for s in SENSOR_COLUMNS)
        regime = REGIME_SQL.replace("op_setting_1", "r.op_setting_1")
        if backlog:
            batch, received = "strftime($hour, '%Y%m%dT%H')", "greatest(f.received_at, $hour)"
            window = "f.batch_hour BETWEEN $from AND $hour"
        else:
            batch, received, window = (
                "strftime(f.batch_hour, '%Y%m%dT%H')",
                "f.received_at",
                "TRUE" if all_hours else "f.batch_hour = $hour",
            )
        order = (
            ""
            if all_hours
            else "ORDER BY md5(strftime($hour, '%Y%m%dT%H') || ':' || f.engine_serial || ':' || f.cycle)"
        )
        return f"""SELECT f.engine_serial, f.cycle, f.event_time,
                   'GW-' || {batch} AS gateway_batch_id,
                   {received} AS gateway_received_at,
                   r.op_setting_1, r.op_setting_2, r.op_setting_3, {regime} AS operating_regime, {sensors}
            FROM feed f JOIN raw r USING (engine_serial, cycle)
            WHERE {window}
            {order}"""

    def busiest_engine(self, start: datetime, end: datetime, subset: str | None = None) -> str | None:
        """The engine with the most flights received in `[start, end)` (ties: lowest serial)."""
        like = f"ESN-{subset}-%" if subset else "%"
        rows = self.query(
            "SELECT engine_serial FROM feed WHERE batch_hour >= $s AND batch_hour < $e "
            "AND engine_serial LIKE $like GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 1",
            {"s": start, "e": end, "like": like},
        )
        return str(rows[0][0]) if rows else None

    def most_flown_engine(self, start: datetime, end: datetime, subset: str | None = None) -> str | None:
        """Of the engines flying in `[start, end)`, the one with the most flights received before
        `start` (ties: lowest serial): the best history for rules that need earlier cycles."""
        like = f"ESN-{subset}-%" if subset else "%"
        rows = self.query(
            "SELECT f.engine_serial FROM feed f WHERE f.batch_hour < $s AND f.engine_serial IN "
            "(SELECT engine_serial FROM feed WHERE batch_hour >= $s AND batch_hour < $e AND engine_serial LIKE $like) "
            "GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 1",
            {"s": start, "e": end, "like": like},
        )
        return str(rows[0][0]) if rows else self.busiest_engine(start, end, subset)

    def first_value(self, engine: str, column: str, start: datetime) -> float | None:
        """`column` of the engine's first flight received at or after `start`."""
        if column not in SENSOR_COLUMNS:
            raise ValueError(f"not a sensor column: {column}")
        rows = self.query(
            f"SELECT r.{column} FROM feed f JOIN raw r USING (engine_serial, cycle) "
            "WHERE f.engine_serial = $e AND f.batch_hour >= $s ORDER BY f.cycle LIMIT 1",
            {"e": engine, "s": start},
        )
        value = rows[0][0] if rows else None
        return float(value) if isinstance(value, int | float) else None

    def is_redelivered(self, hour: datetime) -> bool:
        with self._lock:
            row = self.con.execute(
                "SELECT u('dup:' || strftime($h, '%Y%m%dT%H')) < $rate",
                {"h": hour, "rate": self.config.duplicate_batch_rate},
            ).fetchone()
        return bool(row and row[0])

    def registry_sql(self) -> str:
        return """SELECT engine_serial, $day AS snapshot_date, fd AS cmapss_subset, engine_model,
                   CASE WHEN transfer_day IS NOT NULL AND $day >= $start + transfer_day
                        THEN transfer_base ELSE base_code END AS base_code,
                   install_date,
                   CASE WHEN $day < CAST(first_flight AS DATE) THEN 'in_shop'
                        WHEN $day > CAST(last_flight AS DATE) THEN 'removed'
                        ELSE 'in_service' END AS status,
                   CAST(greatest(
                     install_date,
                     CASE WHEN $day >= CAST(first_flight AS DATE) THEN CAST(first_flight AS DATE) END,
                     CASE WHEN $day > CAST(last_flight AS DATE) THEN CAST(last_flight AS DATE) + 1 END,
                     CASE WHEN transfer_day IS NOT NULL AND $day >= $start + transfer_day
                          THEN $start + transfer_day END
                   ) AS TIMESTAMP) AS updated_at
            FROM engines e JOIN (
              SELECT engine_serial, min(event_time) AS first_flight, max(event_time) AS last_flight
              FROM schedule GROUP BY engine_serial
            ) USING (engine_serial)
            ORDER BY engine_serial"""

    def work_orders_sql(self) -> str:
        return """SELECT work_order_id, engine_serial, base_code, work_order_type, priority, status,
                   engine_cycle_at_open, opened_at, closed_at, labor_hours, updated_at
            FROM wo_changes
            WHERE CAST(updated_at AS DATE) = $day
            ORDER BY updated_at, work_order_id"""

    def render(self, sql: str, params: dict[str, object]) -> bytes:
        from pactline.sources.landing import parquet_bytes

        with self._lock:
            return parquet_bytes(self.con, sql, params)

    def query(self, sql: str, params: dict[str, object] | None = None) -> list[tuple[object, ...]]:
        with self._lock:
            return self.con.execute(sql, params or {}).fetchall()


@lru_cache(maxsize=4)
def get_simulation(cmapss_dir: str, config: SimConfig) -> Simulation:
    """One plan per process and configuration (building it takes about a second)."""
    return Simulation(Path(cmapss_dir), config)


def utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)
