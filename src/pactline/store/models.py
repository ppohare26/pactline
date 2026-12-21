"""Metadata store tables (data model §2, ADR-0003): SQLAlchemy 2 models for PostgreSQL and SQLite.

The database enforces what must never be wrong, whatever code writes to it:

* reconciliation holds for every successful run (FR-10, `ck_run_reconciled`);
* a warned row is a valid row (`ck_run_warned`);
* one open incident per (asset, rule) fingerprint (FR-17, partial unique index);
* an active contract version is immutable (FR-02, trigger in the migration);
* every status column holds one of its allowed values.

JSON columns are `JSONB` on PostgreSQL and JSON text on SQLite (one type, two variants).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

# BIGINT keys on PostgreSQL; INTEGER on SQLite, where only INTEGER PRIMARY KEY autoincrements.
Id = BigInteger().with_variant(Integer(), "sqlite")
Json = JSON().with_variant(JSONB(), "postgresql")


class UtcDateTime(TypeDecorator[datetime]):
    """TIMESTAMPTZ on PostgreSQL. SQLite keeps no zone, so values are stored in UTC and read
    back as UTC: every timestamp the store returns is timezone-aware."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is not None and value.tzinfo is not None and dialect.name == "sqlite":
            return value.astimezone(UTC).replace(tzinfo=None)
        return value

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value


NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

RUN_KINDS = ("load", "replay", "gold_check", "check")
ALERT_STATUSES = ("logged", "sent", "failed", "suppressed")
ALERT_CHANNELS = ("log", "slack", "discord")
RUN_STATUSES = ("succeeded", "blocked", "no_delivery", "nothing_to_replay", "failed")
CHECK_KINDS = ("schema", "rule", "dataset", "sla", "reconciliation", "anomaly")
SEVERITIES = ("error", "warning", "info")
INCIDENT_SEVERITIES = ("critical", "high", "medium", "low")
INCIDENT_STATUSES = ("open", "acknowledged", "resolved")
INCIDENT_EVENTS = ("opened", "recurred", "passed_again", "acknowledged", "resolved", "auto_resolved", "note")
BATCH_STATUSES = ("open", "replayed", "discarded", "cleared")
CONTRACT_STATUSES = ("draft", "active", "deprecated", "retired", "proposed")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


class DataProduct(Base):
    __tablename__ = "data_product"

    id: Mapped[int] = mapped_column(Id, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    domain: Mapped[str | None] = mapped_column(String(200))
    owner: Mapped[str | None] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime())

    contracts: Mapped[list[Contract]] = relationship(back_populates="data_product")


class Contract(Base):
    """One registered version of an ODCS contract."""

    __tablename__ = "contract"
    __table_args__ = (
        UniqueConstraint("odcs_id", "version", name="uq_contract_version"),
        CheckConstraint(_in("status", CONTRACT_STATUSES), name="status"),
        CheckConstraint("length(checksum) = 64", name="checksum"),
    )

    id: Mapped[int] = mapped_column(Id, primary_key=True)
    data_product_id: Mapped[int | None] = mapped_column(ForeignKey("data_product.id"))
    odcs_id: Mapped[str] = mapped_column(String(200))
    version: Mapped[str] = mapped_column(String(50))
    status: Mapped[str] = mapped_column(String(20))
    yaml: Mapped[str] = mapped_column(Text)
    checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime())
    created_by: Mapped[str | None] = mapped_column(String(200))

    data_product: Mapped[DataProduct | None] = relationship(back_populates="contracts")
    rules: Mapped[list[ContractRule]] = relationship(back_populates="contract")


class ContractRule(Base):
    __tablename__ = "contract_rule"
    __table_args__ = (
        UniqueConstraint("contract_id", "rule_key", name="uq_contract_rule_key"),
        CheckConstraint(_in("severity", SEVERITIES), name="severity"),
    )

    id: Mapped[int] = mapped_column(Id, primary_key=True)
    contract_id: Mapped[int] = mapped_column(ForeignKey("contract.id"))
    rule_key: Mapped[str] = mapped_column(String(300))
    object_name: Mapped[str] = mapped_column(String(200))
    column_name: Mapped[str | None] = mapped_column(String(200))
    rule_type: Mapped[str] = mapped_column(String(50))
    severity: Mapped[str] = mapped_column(String(10))
    dimension: Mapped[str | None] = mapped_column(String(50))
    params: Mapped[dict[str, Any] | None] = mapped_column(Json)

    contract: Mapped[Contract] = relationship(back_populates="rules")


class ContractChange(Base):
    __tablename__ = "contract_change"
    __table_args__ = (
        CheckConstraint("classification IN ('breaking', 'non_breaking')", name="classification"),
    )

    id: Mapped[int] = mapped_column(Id, primary_key=True)
    contract_id: Mapped[int] = mapped_column(ForeignKey("contract.id"))
    from_version: Mapped[str] = mapped_column(String(50))
    to_version: Mapped[str] = mapped_column(String(50))
    classification: Mapped[str] = mapped_column(String(20))
    diff: Mapped[dict[str, Any]] = mapped_column(Json)
    source_ref: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime())


class PipelineRun(Base):
    """One engine run over one batch: a pipeline load, a replay, a gold check or `pactline check`."""

    __tablename__ = "pipeline_run"
    __table_args__ = (
        CheckConstraint(_in("kind", RUN_KINDS), name="kind"),
        CheckConstraint(_in("status", RUN_STATUSES), name="status"),
        CheckConstraint(
            "status <> 'succeeded' OR rows_in = rows_valid + rows_quarantined + rows_deduplicated",
            name="reconciled",
        ),
        # A run whose counts do not add up is recorded as `failed`, never as `succeeded`.
        CheckConstraint("status <> 'succeeded' OR rows_warned <= rows_valid", name="warned"),
        Index("ix_pipeline_run_asset_started", "asset_key", "started_at"),
        Index("ix_pipeline_run_orchestrator", "orchestrator_run_id"),
    )

    id: Mapped[int] = mapped_column(Id, primary_key=True)
    orchestrator_run_id: Mapped[str] = mapped_column(String(64))  # the engine run id (Dagster's run id)
    kind: Mapped[str] = mapped_column(String(20))
    asset_key: Mapped[str] = mapped_column(String(300))  # e.g. silver/engine_telemetry
    object_name: Mapped[str] = mapped_column(String(200))
    partition_key: Mapped[str] = mapped_column(String(128))  # the batch id
    status: Mapped[str] = mapped_column(String(20))
    started_at: Mapped[datetime] = mapped_column(UtcDateTime())
    ended_at: Mapped[datetime] = mapped_column(UtcDateTime())
    rows_in: Mapped[int] = mapped_column(BigInteger)
    rows_valid: Mapped[int] = mapped_column(BigInteger)
    rows_quarantined: Mapped[int] = mapped_column(BigInteger)
    rows_deduplicated: Mapped[int] = mapped_column(BigInteger)
    rows_warned: Mapped[int] = mapped_column(BigInteger)
    duration_s: Mapped[float] = mapped_column(Float)
    code_version: Mapped[str] = mapped_column(String(50))
    contract_odcs_id: Mapped[str] = mapped_column(String(200))
    contract_version: Mapped[str] = mapped_column(String(50))
    contract_id: Mapped[int | None] = mapped_column(ForeignKey("contract.id"))  # set when registered

    checks: Mapped[list[CheckResult]] = relationship(back_populates="run", order_by="CheckResult.id")


class CheckResult(Base):
    __tablename__ = "check_result"
    __table_args__ = (
        CheckConstraint(_in("check_kind", CHECK_KINDS), name="kind"),
        CheckConstraint(_in("severity", SEVERITIES), name="severity"),
        Index("ix_check_result_run", "run_id"),
    )

    id: Mapped[int] = mapped_column(Id, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("pipeline_run.id"))
    rule_id: Mapped[int | None] = mapped_column(ForeignKey("contract_rule.id"))
    check_kind: Mapped[str] = mapped_column(String(20))
    check_key: Mapped[str] = mapped_column(String(300))
    severity: Mapped[str] = mapped_column(String(10))
    passed: Mapped[bool | None] = mapped_column(Boolean)  # None = not evaluated
    failed_rows: Mapped[int | None] = mapped_column(BigInteger)
    observed: Mapped[Any] = mapped_column(Json)
    threshold: Mapped[Any] = mapped_column(Json)
    detail: Mapped[str | None] = mapped_column(Text)
    evaluated_at: Mapped[datetime] = mapped_column(UtcDateTime())

    run: Mapped[PipelineRun] = relationship(back_populates="checks")


class QuarantineBatch(Base):
    """A batch with quarantined rows. The rows themselves stay in the warehouse."""

    __tablename__ = "quarantine_batch"
    __table_args__ = (
        UniqueConstraint("table_ref", "batch_id", name="uq_quarantine_batch"),
        CheckConstraint(_in("status", BATCH_STATUSES), name="status"),
    )

    id: Mapped[int] = mapped_column(Id, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("pipeline_run.id"))  # the run that quarantined
    table_ref: Mapped[str] = mapped_column(String(200))  # object name, e.g. work_orders
    batch_id: Mapped[str] = mapped_column(String(128))
    row_count: Mapped[int] = mapped_column(BigInteger)  # rows still open
    status: Mapped[str] = mapped_column(String(20))
    replay_run_id: Mapped[int | None] = mapped_column(ForeignKey("pipeline_run.id"))
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime())


class MetricObservation(Base):
    """Per-run measurements kept for anomaly baselines (Stage 9)."""

    __tablename__ = "metric_observation"
    __table_args__ = (Index("ix_metric_asset_metric_at", "asset_key", "metric", "observed_at"),)

    id: Mapped[int] = mapped_column(Id, primary_key=True)
    asset_key: Mapped[str] = mapped_column(String(300))
    metric: Mapped[str] = mapped_column(String(100))
    value: Mapped[float] = mapped_column(Float)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("pipeline_run.id"))
    observed_at: Mapped[datetime] = mapped_column(UtcDateTime())


class Incident(Base):
    __tablename__ = "incident"
    __table_args__ = (
        CheckConstraint(_in("severity", INCIDENT_SEVERITIES), name="severity"),
        CheckConstraint(_in("status", INCIDENT_STATUSES), name="status"),
        CheckConstraint("status <> 'resolved' OR resolved_at IS NOT NULL", name="resolved_at"),
        CheckConstraint(
            "status = 'open' OR acknowledged_at IS NOT NULL OR resolved_at IS NOT NULL", name="lifecycle"
        ),
        # One open (or acknowledged) incident per fingerprint; resolved ones are history.
        Index(
            "uq_incident_open_fingerprint",
            "fingerprint",
            unique=True,
            postgresql_where=text("status <> 'resolved'"),
            sqlite_where=text("status <> 'resolved'"),
        ),
        Index("ix_incident_status_opened", "status", "opened_at"),
    )

    id: Mapped[int] = mapped_column(Id, primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(16))
    asset_key: Mapped[str] = mapped_column(String(300))
    rule_key: Mapped[str] = mapped_column(String(300))
    title: Mapped[str] = mapped_column(String(500))
    severity: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(15))
    opened_at: Mapped[datetime] = mapped_column(UtcDateTime())
    last_seen_at: Mapped[datetime] = mapped_column(UtcDateTime())
    occurrences: Mapped[int] = mapped_column(Integer)
    acknowledged_at: Mapped[datetime | None] = mapped_column(UtcDateTime())
    resolved_at: Mapped[datetime | None] = mapped_column(UtcDateTime())
    root_cause: Mapped[str | None] = mapped_column(Text)
    ai_summary: Mapped[dict[str, Any] | None] = mapped_column(Json)  # Stage 9
    ai_model: Mapped[str | None] = mapped_column(String(100))
    ai_generated_at: Mapped[datetime | None] = mapped_column(UtcDateTime())

    events: Mapped[list[IncidentEvent]] = relationship(back_populates="incident", order_by="IncidentEvent.id")


class IncidentEvent(Base):
    __tablename__ = "incident_event"
    __table_args__ = (
        CheckConstraint(_in("event_type", INCIDENT_EVENTS), name="event_type"),
        Index("ix_incident_event_incident", "incident_id"),
    )

    id: Mapped[int] = mapped_column(Id, primary_key=True)
    incident_id: Mapped[int] = mapped_column(ForeignKey("incident.id"))
    event_type: Mapped[str] = mapped_column(String(20))
    run_id: Mapped[int | None] = mapped_column(ForeignKey("pipeline_run.id"))
    check_result_id: Mapped[int | None] = mapped_column(ForeignKey("check_result.id"))
    actor: Mapped[str | None] = mapped_column(String(200))
    at: Mapped[datetime] = mapped_column(UtcDateTime())
    detail: Mapped[dict[str, Any] | None] = mapped_column(Json)

    incident: Mapped[Incident] = relationship(back_populates="events")


class LineageEdge(Base):
    __tablename__ = "lineage_edge"
    __table_args__ = (CheckConstraint("via IN ('dagster', 'dbt')", name="via"),)

    upstream_asset: Mapped[str] = mapped_column(String(300), primary_key=True)
    downstream_asset: Mapped[str] = mapped_column(String(300), primary_key=True)
    via: Mapped[str] = mapped_column(String(10))
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime())


class Alert(Base):
    """One notification attempt per incident event (Stage 8, FR-19): `logged` without a webhook,
    `sent` or `failed` with one, `suppressed` by the rate limit."""

    __tablename__ = "alert"
    __table_args__ = (
        CheckConstraint(_in("status", ALERT_STATUSES), name="status"),
        CheckConstraint(_in("channel", ALERT_CHANNELS), name="channel"),
    )

    id: Mapped[int] = mapped_column(Id, primary_key=True)
    incident_id: Mapped[int] = mapped_column(ForeignKey("incident.id"), index=True)
    channel: Mapped[str] = mapped_column(String(50))
    status: Mapped[str] = mapped_column(String(15))
    event_type: Mapped[str | None] = mapped_column(String(20))  # opened | recurred
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), index=True)
    sent_at: Mapped[datetime | None] = mapped_column(UtcDateTime())
    error: Mapped[str | None] = mapped_column(Text)


# Tables the application role may not delete from (data model §2, NFR-07).
APPEND_ONLY = (
    "contract",
    "contract_rule",
    "contract_change",
    "pipeline_run",
    "check_result",
    "incident",
    "incident_event",
    "metric_observation",
    "alert",
    "data_product",
)
