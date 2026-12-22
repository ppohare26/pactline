"""Pactline REST API (FR-22; architecture §5, ADR-0009).

* Versioned under `/api/v1`; OpenAPI at `/api/v1/openapi.json`, docs at `/docs`.
* Every error is `{"error": {"code", "message", "details"}}`; validation errors are 422 with
  the field paths in `details`.
* Lists use cursor pagination: `limit` (1-200, default 50) and the `next_cursor` of the previous page.
* Read routes need no key: the API binds to 127.0.0.1. Write routes need `X-API-Key` (compared
  in constant time): 401 when it is missing, 403 when it is wrong or writes are not configured.
"""

from __future__ import annotations

import hmac
import json
import logging
from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

import duckdb
from fastapi import APIRouter, Depends, FastAPI, Query, Request, Security
from fastapi import Path as FastApiPath
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.security import APIKeyHeader
from sqlalchemy import Select, and_, exists, func, select, text
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.routing import BaseRoute

from pactline import __version__
from pactline.ai import ollama
from pactline.ai import service as summaries
from pactline.api import schemas as m
from pactline.config import Environment, Settings, get_settings
from pactline.contracts.diff import diff_contracts
from pactline.contracts.loader import ContractError, validate_document
from pactline.contracts.registry import RegistryError, parse_semver
from pactline.engine.runner import EngineError
from pactline.engine.sql import qualified
from pactline.engine.warehouse import existing_tables
from pactline.store import db, incidents, lineage, registry
from pactline.store.incidents import IncidentError
from pactline.store.models import (
    Alert,
    CheckResult,
    Contract,
    ContractChange,
    ContractRule,
    DataProduct,
    Incident,
    IncidentEvent,
    PipelineRun,
    QuarantineBatch,
)

log = logging.getLogger(__name__)

PREFIX = "/api/v1"
DEFAULT_LIMIT, MAX_LIMIT, MAX_ROWS = 50, 200, 100
RELIABILITY_WINDOW = 50  # recent load and gold-check runs per data product


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: Any = None) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details


def _envelope(
    status: int, code: str, message: str, details: Any = None, headers: dict[str, str] | None = None
) -> JSONResponse:
    body = {"error": {"code": code, "message": message, "details": details}}
    return JSONResponse(body, status_code=status, headers=headers)


ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": m.ErrorEnvelope} for code in (400, 401, 403, 404, 409, 422, 503)
}


# ---------------------------------------------------------------- dependencies
def settings_dep(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


SettingsDep = Annotated[Settings, Depends(settings_dep)]


def session_dep(settings: SettingsDep) -> Iterator[Session]:
    with db.session(settings) as s:
        yield s


SessionDep = Annotated[Session, Depends(session_dep)]
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False, description="Needed by write routes.")


def require_key(settings: SettingsDep, key: Annotated[str | None, Security(api_key_header)] = None) -> str:
    if not key:
        raise ApiError(401, "unauthenticated", "this route needs an X-API-Key header")
    expected = settings.api_key.get_secret_value() if settings.api_key else ""
    if not expected:
        raise ApiError(403, "forbidden", "write routes are disabled: PACTLINE_API_KEY is not set")
    if not hmac.compare_digest(key.encode(), expected.encode()):
        raise ApiError(403, "forbidden", "the X-API-Key is not valid")
    return "api"


Writer = Annotated[str, Depends(require_key)]
Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT, description="Page size.")]
Cursor = Annotated[
    str | None, Query(pattern=r"^[1-9][0-9]{0,17}$", description="`next_cursor` of the previous page.")
]
MAX_ID = 2**63 - 1
RunId = Annotated[int, FastApiPath(ge=1, le=MAX_ID)]
BatchId = Annotated[int, FastApiPath(ge=1, le=MAX_ID)]
IncidentId = Annotated[int, FastApiPath(ge=1, le=MAX_ID)]


def _decode_cursor(cursor: str | None) -> int | None:
    return None if cursor is None else int(cursor)


def _encode_cursor(value: int) -> str:
    return str(value)


def _page(
    s: Session, q: Select[Any], id_col: Any, limit: int, cursor: str | None
) -> tuple[list[Any], str | None]:
    """Newest first; the cursor is the last id returned."""
    after = _decode_cursor(cursor)
    if after is not None:
        q = q.where(id_col < after)
    rows = list(s.scalars(q.order_by(id_col.desc()).limit(limit + 1)))
    more = len(rows) > limit
    rows = rows[:limit]
    return rows, _encode_cursor(rows[-1].id) if more and rows else None


def _get(s: Session, model: Any, ident: int, what: str) -> Any:
    row = s.get(model, ident)
    if row is None:
        raise ApiError(404, "not_found", f"{what} {ident} not found")
    return row


# ---------------------------------------------------------------- health
health = APIRouter(tags=["health"])


@health.get("/health", response_model=m.Health)
def get_health() -> m.Health:
    """Liveness: the process answers."""
    return m.Health(status="ok", version=__version__)


@health.get("/ready", response_model=m.Ready, responses=ERRORS)
def get_ready(settings: SettingsDep) -> m.Ready:
    """Readiness: the metadata store answers and is at the newest schema."""
    try:
        engine = db.ready_engine(settings)
        with engine.connect() as con:
            con.execute(text("SELECT 1"))
    except db.StoreError as exc:
        raise ApiError(503, "not_ready", str(exc)) from exc
    return m.Ready(status="ready", revision=db.head_revision())


# ---------------------------------------------------------------- data products and contracts
catalog = APIRouter(tags=["contracts"], responses=ERRORS)


def _error_failure(run_id: Any) -> Any:
    return exists().where(
        CheckResult.run_id == run_id, CheckResult.severity == "error", CheckResult.passed.is_(False)
    )


@catalog.get("/data-products", response_model=list[m.DataProductOut])
def list_products(s: SessionDep) -> list[m.DataProductOut]:
    """Data products with their contracts and a reliability score: the share of their most
    recent load and gold-check runs that succeeded with no failed error-severity check."""
    out = []
    for p in s.scalars(select(DataProduct).order_by(DataProduct.name)):
        ids = sorted(set(s.scalars(select(Contract.odcs_id).where(Contract.data_product_id == p.id))))
        recent = (
            select(PipelineRun.id, PipelineRun.status)
            .where(PipelineRun.contract_odcs_id.in_(ids), PipelineRun.kind.in_(("load", "gold_check")))
            .order_by(PipelineRun.id.desc())
            .limit(RELIABILITY_WINDOW)
            .subquery()
        )
        total, good = s.execute(
            select(
                func.count(),
                func.count().filter(and_(recent.c.status == "succeeded", ~_error_failure(recent.c.id))),
            ).select_from(recent)
        ).one()
        score = round(good / total, 4) if total else None
        out.append(m.DataProductOut(id=p.id, name=p.name, domain=p.domain, owner=p.owner,
                                    description=p.description, contracts=ids, runs_considered=total,
                                    reliability_score=score))  # fmt: skip
    return out


def _versions(s: Session, odcs_id: str) -> list[Contract]:
    rows = list(s.scalars(select(Contract).where(Contract.odcs_id == odcs_id)))
    if not rows:
        raise ApiError(404, "not_found", f"contract {odcs_id!r} is not registered")
    return sorted(rows, key=lambda c: parse_semver(c.version), reverse=True)


@catalog.get("/contracts", response_model=list[m.ContractSummary])
def list_contracts(s: SessionDep) -> list[Contract]:
    """The newest registered version of every contract."""
    latest: dict[str, Contract] = {}
    for c in s.scalars(select(Contract)):
        if c.odcs_id not in latest or parse_semver(c.version) > parse_semver(latest[c.odcs_id].version):
            latest[c.odcs_id] = c
    return [latest[k] for k in sorted(latest)]


@catalog.get("/contracts/{odcs_id}", response_model=m.ContractDetail)
def get_contract(
    odcs_id: str,
    s: SessionDep,
    version: Annotated[
        str | None, Query(max_length=50, description="A registered version; default: newest.")
    ] = None,
) -> m.ContractDetail:
    """A version of a contract (the newest by default), with its YAML and compiled rules."""
    versions = _versions(s, odcs_id)
    c = versions[0] if version is None else next((v for v in versions if v.version == version), None)
    if c is None:
        raise ApiError(404, "not_found", f"contract {odcs_id!r} has no version {version!r}")
    rules = s.scalars(
        select(ContractRule).where(ContractRule.contract_id == c.id).order_by(ContractRule.rule_key)
    )
    product = s.get(DataProduct, c.data_product_id) if c.data_product_id else None
    return m.ContractDetail(
        **m.ContractSummary.model_validate(c).model_dump(), yaml=c.yaml,
        data_product=product.name if product else None,
        rules=[m.ContractRuleOut.model_validate(r) for r in rules],
    )  # fmt: skip


@catalog.get("/contracts/{odcs_id}/versions", response_model=m.ContractVersions)
def get_versions(odcs_id: str, s: SessionDep) -> m.ContractVersions:
    """Every registered version, newest first, and the classified change between versions."""
    versions = _versions(s, odcs_id)
    changes = s.scalars(
        select(ContractChange)
        .where(ContractChange.contract_id.in_([v.id for v in versions]))
        .order_by(ContractChange.id.desc())
    )
    return m.ContractVersions(
        odcs_id=odcs_id,
        versions=[m.ContractSummary.model_validate(v) for v in versions],
        changes=[m.ContractChangeOut.model_validate(c) for c in changes],
    )


def _parse(s: Session, text_: str, field: str) -> Any:
    try:
        doc = registry.load_yaml(text_, field)
        report = validate_document(doc, field, registry.registered_known(s, doc))
    except ContractError as exc:
        raise ApiError(422, "invalid_contract", f"{field} is not a valid contract", exc.problems) from exc
    if report.contract is None:
        raise ApiError(422, "invalid_contract", f"{field} is not a valid contract", report.problems)
    return report.contract


@catalog.post("/contracts/validate", response_model=m.ValidateOut)
def validate(body: m.YamlBody, s: SessionDep) -> m.ValidateOut:
    """Validate a contract against ODCS v3.2.0, the Pactline extension and lint rules.
    Relationships may point at any registered contract."""
    try:
        doc = registry.load_yaml(body.yaml)
    except ContractError as exc:
        return m.ValidateOut(valid=False, problems=exc.problems)
    report = validate_document(doc, "request", registry.registered_known(s, doc))
    c = report.contract
    return m.ValidateOut(valid=c is not None, id=c.id if c else None, version=c.version if c else None,
                         problems=list(report.problems))  # fmt: skip


@catalog.post("/contracts/diff", response_model=m.DiffOut)
def diff(body: m.DiffBody, s: SessionDep) -> m.DiffOut:
    """Classify the changes between two versions of a contract (BC rules)."""
    report = diff_contracts(_parse(s, body.old, "old"), _parse(s, body.new, "new"))
    return m.DiffOut(
        old_version=report.old_version, new_version=report.new_version, verdict=report.verdict,
        breaking=report.breaking, version_problem=report.version_problem,
        changes=[m.ChangeOut(bc=c.bc, label=c.label, path=c.path, message=c.message) for c in report.changes],
    )  # fmt: skip


@catalog.post("/contracts", response_model=m.PublishOut, status_code=201)
def publish(body: m.PublishBody, s: SessionDep, actor: Writer) -> Any:
    """Register a new contract version. The same version with the same content returns 200;
    with other content, an older version or a breaking change without a major bump, 409."""
    contract = _parse(s, body.yaml, "yaml")
    try:
        done = registry.publish(s, contract, body.yaml, created_by=actor, source_ref=body.source_ref)
    except RegistryError as exc:
        raise ApiError(409, "version_conflict", str(exc)) from exc
    out = m.PublishOut(id=done.contract_id, odcs_id=done.odcs_id, version=done.version, checksum=done.checksum,
                       created=done.created, verdict=done.verdict, rules=done.rules)  # fmt: skip
    return out if done.created else JSONResponse(out.model_dump(), status_code=200)


# ---------------------------------------------------------------- runs
runs = APIRouter(tags=["runs"], responses=ERRORS)


@runs.get("/runs", response_model=m.RunPage)
def list_runs(
    s: SessionDep,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
    asset: Annotated[str | None, Query(max_length=300)] = None,
    kind: Annotated[str | None, Query(max_length=20)] = None,
    status: Annotated[str | None, Query(max_length=20)] = None,
) -> m.RunPage:
    """Engine runs, newest first."""
    q = select(PipelineRun)
    for col, value in (
        (PipelineRun.asset_key, asset),
        (PipelineRun.kind, kind),
        (PipelineRun.status, status),
    ):
        if value is not None:
            q = q.where(col == value)
    rows, nxt = _page(s, q, PipelineRun.id, limit, cursor)
    return m.RunPage(items=[m.RunOut.model_validate(r) for r in rows], next_cursor=nxt)


@runs.get("/runs/{run_id}", response_model=m.RunOut)
def get_run(run_id: RunId, s: SessionDep) -> Any:
    return _get(s, PipelineRun, run_id, "run")


@runs.get("/runs/{run_id}/checks", response_model=m.CheckPage)
def get_checks(run_id: RunId, s: SessionDep, limit: Limit = MAX_LIMIT, cursor: Cursor = None) -> m.CheckPage:
    """Every check result of a run: schema, rules, dataset rules, SLAs and reconciliation."""
    _get(s, PipelineRun, run_id, "run")
    rows, nxt = _page(
        s, select(CheckResult).where(CheckResult.run_id == run_id), CheckResult.id, limit, cursor
    )
    return m.CheckPage(items=[m.CheckOut.model_validate(r) for r in rows], next_cursor=nxt)


# ---------------------------------------------------------------- quarantine
quarantine = APIRouter(tags=["quarantine"], responses=ERRORS)


@quarantine.get("/quarantine", response_model=m.QuarantinePage)
def list_quarantine(
    s: SessionDep,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
    table: Annotated[str | None, Query(max_length=200)] = None,
    show_all: Annotated[
        bool, Query(alias="all", description="Include replayed, discarded and cleared.")
    ] = False,
) -> m.QuarantinePage:
    """Batches with quarantined rows (open ones unless `all`)."""
    q = select(QuarantineBatch)
    if table is not None:
        q = q.where(QuarantineBatch.table_ref == table)
    if not show_all:
        q = q.where(QuarantineBatch.status == "open")
    rows, nxt = _page(s, q, QuarantineBatch.id, limit, cursor)
    return m.QuarantinePage(items=[m.QuarantineOut.model_validate(r) for r in rows], next_cursor=nxt)


def _cell(v: Any) -> Any:
    if isinstance(v, datetime | date):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, float) and v != v:  # NaN is not JSON
        return None
    if isinstance(v, list | tuple):
        return [_cell(x) for x in v]
    if v is None or isinstance(v, bool | int | float | str):
        return v
    return str(v)


def _warehouse_error(exc: duckdb.Error) -> ApiError:
    return ApiError(503, "warehouse_busy", "the warehouse is in use by another process; retry shortly",
                    {"reason": type(exc).__name__})  # fmt: skip


@quarantine.get("/quarantine/{batch_id}/rows", response_model=m.QuarantineRows)
def quarantine_rows(
    batch_id: BatchId,
    s: SessionDep,
    settings: SettingsDep,
    limit: Annotated[int, Query(ge=1, le=MAX_ROWS, description="Rows to return (capped).")] = 20,
) -> m.QuarantineRows:
    """The batch's open quarantined rows with the rules each fails (at most 100)."""
    batch = _get(s, QuarantineBatch, batch_id, "quarantined batch")
    rows: list[dict[str, Any]] = []
    path = Path(settings.warehouse_path)
    if path.exists():
        try:
            with duckdb.connect(str(path), read_only=True) as con:
                if batch.table_ref in existing_tables(con, "quarantine"):
                    cur = con.execute(
                        # the table name is quoted by `qualified` and was checked against the catalog
                        f'SELECT * FROM {qualified("quarantine", batch.table_ref)} WHERE "_batch_id" = $b '  # noqa: S608  # nosec B608
                        "AND \"_replay_status\" = 'open' ORDER BY ALL LIMIT $n",
                        {"b": batch.batch_id, "n": limit},
                    )
                    names = [d[0] for d in cur.description or []]
                    rows = [{k: _cell(v) for k, v in zip(names, r, strict=True)} for r in cur.fetchall()]
        except duckdb.Error as exc:
            raise _warehouse_error(exc) from exc
    return m.QuarantineRows(batch=m.QuarantineOut.model_validate(batch), limit=limit, rows=rows)


@quarantine.post("/quarantine/{batch_id}/replay", response_model=m.ReplayOut)
def replay(batch_id: BatchId, settings: SettingsDep, _: Writer) -> m.ReplayOut:
    """Replay the batch against its current contract; rows that now pass reach silver once.
    Incidents whose rule no quarantined row fails any more are resolved."""
    from pactline.pipelines.core import PartitionError, Pipeline
    from pactline.pipelines.recovery import replay_batches
    from pactline.pipelines.specs import SOURCES

    with db.session(settings) as s:
        batch = _get(s, QuarantineBatch, batch_id, "quarantined batch")
        table, key = batch.table_ref, batch.batch_id
        before = set(s.scalars(select(Incident.id).where(Incident.status == "resolved")))
        contract = None
        if table not in SOURCES:  # loaded with `pactline check`: replay against its registered contract
            run = s.get(PipelineRun, batch.run_id)
            registered = (
                list(s.scalars(select(Contract).where(Contract.odcs_id == run.contract_odcs_id)))
                if run
                else []
            )
            rows = sorted(registered, key=lambda c: parse_semver(c.version), reverse=True)
            if not rows:
                raise ApiError(
                    409, "no_contract", f"{table} is not a pipeline table and its contract is not registered"
                )
            contract = registry.stored_contract(s, rows[0])
    if batch.status != "open":
        raise ApiError(409, "not_open", f"batch {batch_id} is {batch.status}; nothing to replay")
    try:
        [result] = replay_batches(Pipeline(settings), table, [key], contract)
    except duckdb.Error as exc:
        raise _warehouse_error(exc) from exc
    except (PartitionError, EngineError, ContractError) as exc:
        raise ApiError(409, "replay_refused", str(exc)) from exc
    with db.session(settings) as s:
        batch = _get(s, QuarantineBatch, batch_id, "quarantined batch")
        resolved = sorted(set(s.scalars(select(Incident.id).where(Incident.status == "resolved"))) - before)
        c = result.counts
        return m.ReplayOut(
            batch=m.QuarantineOut.model_validate(batch), status=result.status,
            contract_version=result.contract_version, rows_in=c.rows_in, rows_replayed=c.rows_valid,
            rows_still_quarantined=c.rows_quarantined, rows_deduplicated=c.rows_deduplicated,
            incidents_resolved=resolved,
        )  # fmt: skip


@quarantine.post("/quarantine/{batch_id}/discard", response_model=m.DiscardOut)
def discard(batch_id: BatchId, settings: SettingsDep, _: Writer) -> m.DiscardOut:
    """Discard the batch's open rows: kept for audit, never replayed."""
    from pactline.pipelines.core import PartitionError, Pipeline
    from pactline.pipelines.recovery import discard_batch

    with db.session(settings) as s:
        batch = _get(s, QuarantineBatch, batch_id, "quarantined batch")
        table, key, status = batch.table_ref, batch.batch_id, batch.status
    if status != "open":
        raise ApiError(409, "not_open", f"batch {batch_id} is {status}; nothing to discard")
    try:
        n = discard_batch(Pipeline(settings), table, key)
    except duckdb.Error as exc:
        raise _warehouse_error(exc) from exc
    except PartitionError as exc:
        raise ApiError(409, "discard_refused", str(exc)) from exc
    with db.session(settings) as s:
        batch = _get(s, QuarantineBatch, batch_id, "quarantined batch")
        return m.DiscardOut(batch=m.QuarantineOut.model_validate(batch), rows_discarded=n)


# ---------------------------------------------------------------- incidents
incident_routes = APIRouter(tags=["incidents"], responses=ERRORS)


@incident_routes.get("/incidents", response_model=m.IncidentPage)
def list_incidents(
    s: SessionDep,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
    status: Annotated[str | None, Query(max_length=15)] = None,
    severity: Annotated[str | None, Query(max_length=10)] = None,
    asset: Annotated[str | None, Query(max_length=300)] = None,
) -> m.IncidentPage:
    """Incidents, newest first."""
    q = select(Incident)
    for col, value in ((Incident.status, status), (Incident.severity, severity), (Incident.asset_key, asset)):
        if value is not None:
            q = q.where(col == value)
    rows, nxt = _page(s, q, Incident.id, limit, cursor)
    return m.IncidentPage(items=[m.IncidentOut.model_validate(r) for r in rows], next_cursor=nxt)


@incident_routes.get("/incidents/{incident_id}", response_model=m.IncidentDetail)
def get_incident(incident_id: IncidentId, s: SessionDep) -> m.IncidentDetail:
    """An incident with its blast radius: every asset downstream of it (FR-18)."""
    incident = _get(s, Incident, incident_id, "incident")
    radius = [a for a, _ in lineage.walk(s, incident.asset_key, "downstream")]
    sent = s.scalars(select(Alert).where(Alert.incident_id == incident.id).order_by(Alert.id)).all()
    return m.IncidentDetail(
        **m.IncidentOut.model_validate(incident).model_dump(),
        blast_radius=radius,
        alerts=[m.AlertOut.model_validate(a) for a in sent],
        summary=m.SummaryOut.model_validate(summaries.current(s, incident)),
    )


@incident_routes.post("/incidents/{incident_id}/summary", response_model=m.SummaryOut)
def summarize_incident(incident_id: IncidentId, settings: SettingsDep, _: Writer) -> Any:
    """Ask the local model for a summary of the incident's metadata (FR-20). A grounded summary is
    stored and returned; otherwise the template is returned with `fallback_reason`. Takes seconds
    (the model runs on this machine). Not mounted in demo mode."""
    try:
        return summaries.generate(settings, incident_id, ollama.from_settings(settings), settings.ai_model)
    except summaries.IncidentNotFoundError as exc:
        raise ApiError(404, "not_found", str(exc)) from exc


@incident_routes.get("/alerts", response_model=m.AlertPage)
def list_alerts(
    s: SessionDep,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
    status: Annotated[str | None, Query(max_length=15)] = None,
) -> m.AlertPage:
    """Alerts, newest first (FR-19): logged without a webhook, else sent, failed or suppressed."""
    q = select(Alert)
    if status is not None:
        q = q.where(Alert.status == status)
    rows, nxt = _page(s, q, Alert.id, limit, cursor)
    return m.AlertPage(items=[m.AlertOut.model_validate(r) for r in rows], next_cursor=nxt)


@incident_routes.get("/incidents/{incident_id}/timeline", response_model=list[m.IncidentEventOut])
def get_timeline(incident_id: IncidentId, s: SessionDep) -> Any:
    """Opened, recurred, passed again, acknowledged, resolved: oldest first."""
    _get(s, Incident, incident_id, "incident")
    return list(
        s.scalars(
            select(IncidentEvent).where(IncidentEvent.incident_id == incident_id).order_by(IncidentEvent.id)
        )
    )


@incident_routes.patch("/incidents/{incident_id}", response_model=m.IncidentOut)
def patch_incident(incident_id: IncidentId, body: m.IncidentPatch, s: SessionDep, actor: Writer) -> Any:
    """Acknowledge or resolve an incident, or record its root cause.
    Allowed: open -> acknowledged -> resolved, open -> resolved."""
    if body.status is None and body.root_cause is None:  # nothing to change
        return _get(s, Incident, incident_id, "incident")
    try:
        return incidents.change(s, incident_id, body.status, body.root_cause, actor=actor)
    except IncidentError as exc:
        raise ApiError(404 if exc.code == "not_found" else 409, exc.code, str(exc)) from exc


# ---------------------------------------------------------------- lineage
lineage_routes = APIRouter(tags=["lineage"], responses=ERRORS)


@lineage_routes.get("/lineage", response_model=m.LineageOut)
def get_lineage(s: SessionDep, asset: Annotated[str, Query(min_length=1, max_length=300)]) -> m.LineageOut:
    """Everything upstream and downstream of an asset (e.g. `silver/engine_telemetry`)."""
    up, down = lineage.walk(s, asset, "upstream"), lineage.walk(s, asset, "downstream")
    if not up and not down:
        raise ApiError(
            404, "not_found", f"no lineage for {asset!r} (unknown asset, or lineage not refreshed)"
        )
    keep = {asset} | {a for a, _ in up} | {a for a, _ in down}
    edges = [e for e in lineage.stored_edges(s) if e.upstream in keep and e.downstream in keep]
    return m.LineageOut(
        asset=asset,
        upstream=[m.LineageNode(asset=a, depth=d) for a, d in up],
        downstream=[m.LineageNode(asset=a, depth=d) for a, d in down],
        edges=[m.LineageEdgeOut(upstream=e.upstream, downstream=e.downstream, via=e.via) for e in edges],
    )


# ---------------------------------------------------------------- the app
def _needs_key(route: BaseRoute) -> bool:
    """True for a route that depends, directly or through a sub-dependency, on `require_key`."""
    if not isinstance(route, APIRoute):
        return False
    pending = list(route.dependant.dependencies)
    while pending:
        dep = pending.pop()
        if dep.call is require_key:
            return True
        pending.extend(dep.dependencies)
    return False


def _read_only(router: APIRouter) -> APIRouter:
    """A copy of `router` without the routes that need the API key (tags and responses travel
    with each route, so the copy documents them the same way)."""
    copy = APIRouter()
    copy.routes.extend(r for r in router.routes if not _needs_key(r))
    return copy


def create_app(settings: Settings | None = None) -> FastAPI:
    app = FastAPI(
        title="Pactline API",
        version=__version__,
        description="Contracts, runs, quarantine, incidents and lineage of a Pactline installation.",
        openapi_url=f"{PREFIX}/openapi.json",
        docs_url="/docs",
        redoc_url=None,
    )
    app.state.settings = settings or get_settings()
    from pactline.api.chaos import ChaosLab, chaos_routes  # imports this module's dependencies

    app.state.chaos = ChaosLab(app.state.settings)
    demo = app.state.settings.env is Environment.DEMO
    for router in (health, catalog, runs, quarantine, incident_routes, lineage_routes, chaos_routes):
        if demo:
            # Demo mode is read-only by construction: routes that need the API key are not mounted,
            # so they are absent from the router and the OpenAPI document and answer 404
            # (T-API-005). A filtered copy keeps the module-level routers intact for other apps.
            router = _read_only(router)
        app.include_router(router, prefix=PREFIX)

    @app.exception_handler(ApiError)
    def api_error(_r: Request, exc: ApiError) -> JSONResponse:
        return _envelope(exc.status, exc.code, exc.message, exc.details)

    @app.exception_handler(RequestValidationError)
    def validation_error(_r: Request, exc: RequestValidationError) -> JSONResponse:
        details = [{"loc": list(e.get("loc", ())), "msg": str(e.get("msg", "")), "type": str(e.get("type", ""))}
                   for e in exc.errors()]  # fmt: skip
        return _envelope(
            422, "validation_error", "the request is not valid", json.loads(json.dumps(details, default=str))
        )

    @app.exception_handler(StarletteHTTPException)
    def http_error(_r: Request, exc: StarletteHTTPException) -> JSONResponse:
        if demo and exc.status_code == 405:
            # A write route that shares its path with a read (POST /contracts, PATCH /incidents/{id})
            # is as absent as any other in demo mode: answer 404, not 405 (T-API-005).
            return _envelope(404, "not_found", "Not Found")
        codes = {404: "not_found", 405: "method_not_allowed"}
        code = codes.get(exc.status_code, "http_error")
        return _envelope(exc.status_code, code, str(exc.detail), headers=getattr(exc, "headers", None))

    @app.exception_handler(db.StoreError)
    def store_error(_r: Request, exc: db.StoreError) -> JSONResponse:
        log.error("metadata store unavailable", extra={"error": str(exc)})
        return _envelope(503, "store_unavailable", "the metadata store is not available")

    @app.exception_handler(Exception)
    def unexpected(_r: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled API error")
        return _envelope(500, "internal_error", "unexpected error; see the server log")

    return app
