"""Request and response bodies of the REST API (published in the OpenAPI document)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Orm(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ErrorBody(BaseModel):
    code: str
    message: str
    details: Any = None


class ErrorEnvelope(BaseModel):
    error: ErrorBody


class Health(BaseModel):
    status: Literal["ok"]
    version: str


class Ready(BaseModel):
    status: Literal["ready"]
    revision: str


# ---------------------------------------------------------------- data products and contracts
class DataProductOut(BaseModel):
    id: int
    name: str
    domain: str | None
    owner: str | None
    description: str | None
    contracts: list[str]
    runs_considered: int
    reliability_score: float | None = Field(
        description="Share of recent load and gold-check runs with no error failure."
    )


class ContractSummary(Orm):
    id: int
    odcs_id: str
    version: str
    status: str
    checksum: str
    created_at: datetime
    created_by: str | None


class ContractRuleOut(Orm):
    rule_key: str
    object_name: str
    column_name: str | None
    rule_type: str
    severity: str
    dimension: str | None


class ContractDetail(ContractSummary):
    yaml: str
    data_product: str | None
    rules: list[ContractRuleOut]


class ContractChangeOut(Orm):
    from_version: str
    to_version: str
    classification: str
    diff: dict[str, Any]
    source_ref: str | None
    created_at: datetime


class ContractVersions(BaseModel):
    odcs_id: str
    versions: list[ContractSummary]
    changes: list[ContractChangeOut]


class YamlBody(BaseModel):
    yaml: str = Field(min_length=1, max_length=1_000_000, description="An ODCS v3.2.0 contract document.")


class PublishBody(YamlBody):
    source_ref: str | None = Field(default=None, max_length=200)


class ValidateOut(BaseModel):
    valid: bool
    id: str | None = None
    version: str | None = None
    problems: list[str]


class DiffBody(BaseModel):
    old: str = Field(min_length=1, max_length=1_000_000)
    new: str = Field(min_length=1, max_length=1_000_000)


class ChangeOut(BaseModel):
    bc: str
    label: str
    path: str
    message: str


class DiffOut(BaseModel):
    old_version: str
    new_version: str
    verdict: str
    breaking: bool
    version_problem: str | None
    changes: list[ChangeOut]


class PublishOut(BaseModel):
    id: int
    odcs_id: str
    version: str
    checksum: str
    created: bool
    verdict: str | None
    rules: int


# ---------------------------------------------------------------- runs
class RunOut(Orm):
    id: int
    orchestrator_run_id: str
    kind: str
    asset_key: str
    object_name: str
    partition_key: str
    status: str
    started_at: datetime
    ended_at: datetime
    rows_in: int
    rows_valid: int
    rows_quarantined: int
    rows_deduplicated: int
    rows_warned: int
    duration_s: float
    code_version: str
    contract_odcs_id: str
    contract_version: str


class CheckOut(Orm):
    id: int
    check_kind: str
    check_key: str
    severity: str
    passed: bool | None
    failed_rows: int | None
    observed: Any = None
    threshold: Any = None
    detail: str | None
    rule_id: int | None


class RunPage(BaseModel):
    items: list[RunOut]
    next_cursor: str | None


class CheckPage(BaseModel):
    items: list[CheckOut]
    next_cursor: str | None


# ---------------------------------------------------------------- quarantine
class QuarantineOut(Orm):
    id: int
    table_ref: str
    batch_id: str
    row_count: int
    status: str
    run_id: int
    replay_run_id: int | None
    updated_at: datetime


class QuarantinePage(BaseModel):
    items: list[QuarantineOut]
    next_cursor: str | None


class QuarantineRows(BaseModel):
    batch: QuarantineOut
    limit: int
    rows: list[dict[str, Any]]


class ReplayOut(BaseModel):
    batch: QuarantineOut
    status: str
    contract_version: str
    rows_in: int
    rows_replayed: int
    rows_still_quarantined: int
    rows_deduplicated: int
    incidents_resolved: list[int]


class DiscardOut(BaseModel):
    batch: QuarantineOut
    rows_discarded: int


# ---------------------------------------------------------------- incidents
class IncidentOut(Orm):
    id: int
    fingerprint: str
    asset_key: str
    rule_key: str
    title: str
    severity: str
    status: str
    opened_at: datetime
    last_seen_at: datetime
    occurrences: int
    acknowledged_at: datetime | None
    resolved_at: datetime | None
    root_cause: str | None


class AlertOut(Orm):
    id: int
    incident_id: int
    channel: str = Field(description="log (no webhook), slack or discord.")
    status: str = Field(description="logged, sent, failed or suppressed (rate limit).")
    event_type: str | None
    created_at: datetime
    sent_at: datetime | None
    error: str | None


class AlertPage(BaseModel):
    items: list[AlertOut]
    next_cursor: str | None


class SummaryCite(BaseModel):
    field: str = Field(description="Path of the cited fact, e.g. `checks[0].failed_rows`.")
    value: Any = Field(description="The fact's value when the summary was written.")


class SummaryClaim(BaseModel):
    text: str
    cites: list[SummaryCite]


class SummaryOut(BaseModel):
    """An incident summary (FR-20): every claim cites the metadata facts it states."""

    source: Literal["model", "template"] = Field(description="A local model, or the deterministic template.")
    model: str | None = Field(description="The model that wrote it (also set when its output was rejected).")
    generated_at: datetime
    latency_s: float | None
    fallback_reason: str | None = Field(description="Why the template was used instead of the model.")
    dropped_claims: int = Field(description="Model claims rejected by the grounding check.")
    claims: list[SummaryClaim]
    stale: bool = Field(description="The incident changed after this summary was written.")


class IncidentDetail(IncidentOut):
    blast_radius: list[str] = Field(description="Every asset downstream of the incident's asset.")
    alerts: list[AlertOut] = Field(
        default_factory=list, description="Alerts for this incident, oldest first."
    )
    summary: SummaryOut | None = Field(
        default=None, description="The model summary if one was written, else the template."
    )


class IncidentPage(BaseModel):
    items: list[IncidentOut]
    next_cursor: str | None


class IncidentEventOut(Orm):
    id: int
    event_type: str
    at: datetime
    run_id: int | None
    check_result_id: int | None
    actor: str | None
    detail: dict[str, Any] | None


class IncidentPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["acknowledged", "resolved"] | None = None
    root_cause: str | None = Field(default=None, min_length=1, max_length=2000)


# ---------------------------------------------------------------- lineage
class LineageNode(BaseModel):
    asset: str
    depth: int


class LineageEdgeOut(BaseModel):
    upstream: str
    downstream: str
    via: str


class LineageOut(BaseModel):
    asset: str
    upstream: list[LineageNode]
    downstream: list[LineageNode]
    edges: list[LineageEdgeOut]


# ---------------------------------------------------------------- chaos (Stage 8)
class ChaosScenarioOut(BaseModel):
    id: str
    dq: str
    source: str
    window: str = Field(description="How many partitions the fault covers, e.g. '1 hour'.")
    summary: str
    expected: str


class CoveredScenario(BaseModel):
    dq: str
    summary: str
    covered_by: str = Field(description="The automated tests (or page) that exercise it instead.")


class ChaosScenarios(BaseModel):
    enabled: bool = Field(description="False in demo mode or when PACTLINE_CHAOS_ENABLED is false.")
    default_start: str
    first_day: str
    last_day: str
    scenarios: list[ChaosScenarioOut]
    covered_by_tests: list[CoveredScenario]


class ChaosStart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: str | None = Field(
        default=None,
        pattern=r"^\d{4}-\d{2}-\d{2}(T\d{2})?$",
        description="First partition of the fault window: YYYY-MM-DD or YYYY-MM-DDTHH. Default: day 6.",
    )


class ChaosJobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    scenario: str
    dq: str
    start: str
    days: list[str]
    status: str = Field(description="queued, running, succeeded or failed.")
    created_at: datetime
    started_at: datetime | None
    ended_at: datetime | None
    run_id: str
    partitions: int
    rows_quarantined: int
    blocked: list[str]
    affected: list[str] = Field(description="Batches inside the fault window.")
    incident_ids: list[int] = Field(description="Incidents the job opened or updated.")
    error: str | None
