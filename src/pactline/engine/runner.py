"""Run one batch through the four phases and route it (spec §2, FR-05 to FR-10).

    schema check -> dedup -> single-pass row evaluation -> dataset checks -> routing (one transaction)

Reconciliation (`rows_in = valid + quarantined + deduplicated`) is checked inside the routing
transaction; a mismatch rolls everything back, so no partial state is ever visible (FR-10, NFR-05).
"""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

import duckdb

from pactline.contracts.models import Contract, SchemaFailureMode, SchemaObject, Severity
from pactline.engine import datasets, query
from pactline.engine.datasets import DatasetResult
from pactline.engine.profile import batch_profile
from pactline.engine.rules import CarryIn, CompileContext, RowRule, compile_implicit
from pactline.engine.schema import SchemaFinding, check_schema, describe
from pactline.engine.scope import Scope, own_rows, replace_sql
from pactline.engine.sequence import compile_extension
from pactline.engine.sql import Params, q, qualified
from pactline.engine.warehouse import contract_columns, ensure_layers, existing_tables

_RELATION = re.compile(r"^[a-z_][a-z0-9_]{0,62}(\.[a-z_][a-z0-9_]{0,62})?$")


class EngineError(RuntimeError):
    pass


class ReconciliationError(EngineError):
    pass


@dataclass(frozen=True)
class RuleResult:
    key: str
    source_id: str
    kind: str
    severity: Severity
    failed_rows: int
    note: str | None = None


@dataclass
class RunCounts:
    rows_in: int = 0
    rows_valid: int = 0
    rows_quarantined: int = 0
    rows_deduplicated: int = 0
    rows_warned: int = 0

    @property
    def reconciled(self) -> bool:
        return (
            self.rows_in == self.rows_valid + self.rows_quarantined + self.rows_deduplicated
            and self.rows_warned <= self.rows_valid
        )


@dataclass
class RunResult:
    run_id: str
    contract_id: str
    contract_version: str
    object_name: str
    batch_id: str
    status: str  # succeeded | blocked
    counts: RunCounts
    schema_findings: list[SchemaFinding] = field(default_factory=list)
    rule_results: list[RuleResult] = field(default_factory=list)
    dataset_results: list[DatasetResult] = field(default_factory=list)
    watermark: datetime | None = None
    duration_s: float = 0.0
    phase_seconds: dict[str, float] = field(default_factory=dict)
    profile: dict[str, float] = field(default_factory=dict)  # FR-16 baselines (engine.profile)

    @property
    def failed_dataset_errors(self) -> list[DatasetResult]:
        return [d for d in self.dataset_results if d.severity is Severity.ERROR and d.passed is False]

    @property
    def has_violations(self) -> bool:
        return (
            self.status == "blocked" or self.counts.rows_quarantined > 0 or bool(self.failed_dataset_errors)
        )


def _relation_sql(relation: str) -> str:
    if not _RELATION.match(relation):
        raise EngineError(f"batch relation {relation!r} must be a plain [schema.]table name")
    return ".".join(q(part) for part in relation.split("."))


def _scalar(con: duckdb.DuckDBPyConnection, sql: str, params: dict[str, object] | None = None) -> int:
    row = con.execute(sql, params or {}).fetchone()
    return int(row[0]) if row and row[0] is not None else 0


def _watermark(con: duckdb.DuckDBPyConnection, obj: SchemaObject, silver: str) -> datetime | None:
    """Event-time watermark = newest event time already published in silver (spec §4.2)."""
    late = [
        r for r in obj.quality if r.is_pactline and (r.implementation or {}).get("ruleType") == "lateArrival"
    ]
    if not late:
        return None
    col = (late[0].implementation or {})["eventTimeColumn"]
    row = con.execute(f"SELECT max({q(col)}) FROM {silver}").fetchone()
    value = row[0] if row else None
    return value if isinstance(value, datetime) else None


def compile_rules(
    ctx: CompileContext,
) -> tuple[list[RowRule], list[CarryIn]]:
    rules = compile_implicit(ctx)
    carry: list[CarryIn] = []
    for qr in ctx.obj.quality:
        if qr.is_pactline:
            compiled, ci = compile_extension(ctx, qr)
            rules.extend(compiled)
            if ci:
                carry.append(ci)
    return rules, carry


class _Timer:
    def __init__(self, sink: dict[str, float]) -> None:
        self.sink = sink
        self.last = time.perf_counter()

    def lap(self, name: str) -> None:
        now = time.perf_counter()
        self.sink[name] = round(now - self.last, 3)
        self.last = now


class Engine:
    def __init__(self, con: duckdb.DuckDBPyConnection, sql_timeout_s: float = 10.0) -> None:
        self.con = con
        self.sql_timeout_s = sql_timeout_s

    def run(
        self,
        contract: Contract,
        batch_relation: str,
        *,
        object_name: str | None = None,
        batch_id: str | None = None,
        run_id: str | None = None,
        watermark: datetime | None = None,
        scope: Scope | None = None,
    ) -> RunResult:
        """Validate `batch_relation` and route it. With `scope=Scope(prior_only=True)` the run is a
        partition load: it sees only earlier batches and replaces its own batch atomically."""
        started = time.perf_counter()
        scope = scope or Scope()
        con = self.con
        obj = contract.object(object_name)
        run_id = run_id or uuid.uuid4().hex
        batch_id = batch_id or run_id
        tmp = f"_pl_{uuid.uuid4().hex[:12]}"
        stage, rows, evaluated = f"{tmp}_stage", f"{tmp}_rows", f"{tmp}_eval"
        relation = _relation_sql(batch_relation)
        result = RunResult(
            run_id, contract.id, contract.version, obj.name, batch_id, "succeeded", RunCounts()
        )

        ensure_layers(con, obj)
        source = describe(con, relation)
        result.schema_findings = check_schema(source, obj)
        result.counts.rows_in = _scalar(con, f"SELECT count(*) FROM {relation}")
        blocking = [s for s in result.schema_findings if s.blocking]
        if blocking and contract.schema_failure_mode is SchemaFailureMode.BLOCK_BATCH:
            result.status = "blocked"
            result.duration_s = time.perf_counter() - started
            return result

        columns = contract_columns(obj)
        params = Params()
        stage_started = time.perf_counter()
        try:
            con.execute(
                f"CREATE TEMP TABLE {q(stage)} AS "
                + query.stage_sql(
                    columns, relation, set(source), obj.primary_key, params, batch_id, bool(blocking)
                ),
                params.values,
            )
            result.phase_seconds["stage"] = round(time.perf_counter() - stage_started, 3)
            if not blocking and result.counts.rows_in:
                profile_started = time.perf_counter()
                result.profile = batch_profile(con, obj, q(stage))
                result.phase_seconds["profile"] = round(time.perf_counter() - profile_started, 3)
            if blocking:  # schemaFailureMode = quarantineAll
                self._quarantine_all(obj, stage, run_id, [s.key for s in blocking], result, scope)
            else:
                self._evaluate_and_route(
                    contract, obj, stage, rows, evaluated, run_id, watermark, result, scope
                )
        finally:
            for t in (stage, rows, evaluated):
                con.execute(f"DROP TABLE IF EXISTS {q(t)}")
        result.duration_s = time.perf_counter() - started
        return result

    def _replace_own_batch(self, obj: SchemaObject, batch_id: str, scope: Scope) -> None:
        """Inside the routing transaction: drop the batch's rows from an earlier run (rerun)."""
        if scope.prior_only:
            for layer in ("silver", "quarantine"):
                self.con.execute(replace_sql(layer, obj.name, batch_id))

    def _quarantine_all(
        self,
        obj: SchemaObject,
        stage: str,
        run_id: str,
        keys: list[str],
        result: RunResult,
        scope: Scope,
    ) -> None:
        cols = ", ".join(q(c) for c in obj.column_names)
        self.con.begin()
        try:
            self._replace_own_batch(obj, result.batch_id, scope)
            self.con.execute(
                f'INSERT INTO {qualified("quarantine", obj.name)} BY NAME SELECT {cols}, "_batch_id", '
                f'$run AS "_run_id", "_row_hash", $keys AS "_failed_rules", CAST([] AS VARCHAR[]) AS "_warned_rules", '
                f'$now AS "_quarantined_at", \'open\' AS "_replay_status" FROM {q(stage)}',
                {"run": run_id, "keys": keys, "now": datetime.now(UTC).replace(tzinfo=None)},
            )
            result.counts.rows_quarantined = result.counts.rows_in
            self.check_reconciliation(result)
            self.con.commit()
        except BaseException:
            self.con.rollback()
            raise
        result.rule_results = [
            RuleResult(k, k, "schema", Severity.ERROR, result.counts.rows_in) for k in keys
        ]

    def _evaluate_and_route(
        self,
        contract: Contract,
        obj: SchemaObject,
        stage: str,
        rows: str,
        evaluated: str,
        run_id: str,
        watermark: datetime | None,
        result: RunResult,
        scope: Scope,
    ) -> None:
        con = self.con
        timer = _Timer(result.phase_seconds)
        silver = own_rows("silver", obj.name, result.batch_id, scope)
        compiled = self.evaluate_batch(obj, stage, rows, evaluated, watermark, result, scope, timer)
        result.counts.rows_deduplicated = _scalar(con, f'SELECT count(*) FROM {q(rows)} WHERE "_dup"')

        con.execute(
            f'CREATE OR REPLACE TEMP VIEW {q(rows + "_new")} AS SELECT * FROM {q(rows)} WHERE NOT "_dup"'
        )
        result.dataset_results = datasets.evaluate(
            con, obj, rows + "_new", result.counts.rows_in, self.sql_timeout_s, silver
        )
        con.execute(f"DROP VIEW IF EXISTS {q(rows + '_new')}")
        timer.lap("dataset_checks")

        cols = ", ".join(q(c) for c in obj.column_names)
        batch_only = f'FROM {q(evaluated)} WHERE NOT "_is_context"'
        con.begin()
        try:
            self._replace_own_batch(obj, result.batch_id, scope)
            con.execute(
                f'INSERT INTO {qualified("silver", obj.name)} BY NAME SELECT {cols}, "_batch_id", '
                f'$run AS "_run_id", "_row_hash", "_warned_rules" {batch_only} AND len("_failed_rules") = 0',
                {"run": run_id},
            )
            con.execute(
                f'INSERT INTO {qualified("quarantine", obj.name)} BY NAME SELECT {cols}, "_batch_id", '
                f'$run AS "_run_id", "_row_hash", "_failed_rules", "_warned_rules", $now AS "_quarantined_at", '
                f'\'open\' AS "_replay_status" {batch_only} AND len("_failed_rules") > 0',
                {"run": run_id, "now": datetime.now(UTC).replace(tzinfo=None)},
            )
            counts = con.execute(
                f'SELECT count(*) FILTER (WHERE len("_failed_rules") = 0), '
                f'count(*) FILTER (WHERE len("_failed_rules") > 0), '
                f'count(*) FILTER (WHERE len("_failed_rules") = 0 AND len("_warned_rules") > 0) {batch_only}'
            ).fetchone()
            if counts is None:  # pragma: no cover - an aggregate always returns one row
                raise EngineError("could not count routed rows")
            result.counts.rows_valid, result.counts.rows_quarantined, result.counts.rows_warned = map(
                int, counts
            )
            self.check_reconciliation(result)
            con.commit()
        except BaseException:
            con.rollback()
            raise
        timer.lap("route")

        failures = dict(
            con.execute(
                f'SELECT r, count(*) FROM (SELECT unnest("_failed_rules" || "_warned_rules" || "_info_rules") AS r '
                f"{batch_only}) GROUP BY r"
            ).fetchall()
        )
        result.rule_results = [
            RuleResult(r.key, r.source_id, r.kind, r.severity, int(failures.get(r.key, 0)), r.note)
            for r in compiled
        ]
        timer.lap("rule_counts")

    def evaluate_batch(
        self,
        obj: SchemaObject,
        stage: str,
        rows: str,
        evaluated: str,
        watermark: datetime | None,
        result: RunResult,
        scope: Scope,
        timer: _Timer | None = None,
    ) -> list[RowRule]:
        """Phases 2-3 on a staged batch: flag duplicates into `rows`, then write every rule's verdict
        per row into `evaluated` (`_failed_rules`, `_warned_rules`, `_info_rules`). Routes nothing."""
        con = self.con
        timer = timer or _Timer({})
        silver = own_rows("silver", obj.name, result.batch_id, scope)
        con.execute(
            f"CREATE TEMP TABLE {q(rows)} AS {query.dedup_flag_sql(obj, stage, result.batch_id, scope)}"
        )
        result.watermark = watermark if watermark is not None else _watermark(con, obj, silver)
        params = Params()
        ctx = CompileContext(
            obj, params, existing_tables(con, "silver"), result.watermark, result.batch_id, scope
        )
        compiled, carry = compile_rules(ctx)
        sql = query.eval_sql(obj, rows, compiled, carry, params, silver)
        timer.lap("dedup")
        con.execute(f"CREATE TEMP TABLE {q(evaluated)} AS {sql}", params.values)
        timer.lap("evaluate")
        return compiled

    def check_reconciliation(self, result: RunResult) -> None:
        if not result.counts.reconciled:
            c = result.counts
            raise ReconciliationError(
                f"reconciliation failed for run {result.run_id}: rows_in={c.rows_in} != valid={c.rows_valid} "
                f"+ quarantined={c.rows_quarantined} + deduplicated={c.rows_deduplicated} "
                f"(warned={c.rows_warned})"
            )
