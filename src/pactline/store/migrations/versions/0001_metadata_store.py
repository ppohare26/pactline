"""Metadata store: the tables of data model §2, their constraints, the active-contract
immutability trigger and, on PostgreSQL, the least-privilege roles (NFR-07).

Revision ID: 0001
Revises:
Create Date: 2026-12-19 16:01:06.086145
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


IMMUTABLE = ("odcs_id", "version", "yaml", "checksum")

PG_TRIGGER = """
CREATE FUNCTION pactline_contract_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status = 'active' AND (TG_OP = 'DELETE'
        OR NEW.odcs_id IS DISTINCT FROM OLD.odcs_id OR NEW.version IS DISTINCT FROM OLD.version
        OR NEW.yaml IS DISTINCT FROM OLD.yaml OR NEW.checksum IS DISTINCT FROM OLD.checksum) THEN
        RAISE EXCEPTION 'contract % version % is active and immutable: publish a new version',
            OLD.odcs_id, OLD.version USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER contract_immutable BEFORE UPDATE OR DELETE ON contract
    FOR EACH ROW EXECUTE FUNCTION pactline_contract_immutable();
"""

SQLITE_TRIGGERS = (
    f"""CREATE TRIGGER contract_immutable BEFORE UPDATE OF {", ".join(IMMUTABLE)} ON contract
    FOR EACH ROW WHEN OLD.status = 'active' AND ({" OR ".join(f"NEW.{c} IS NOT OLD.{c}" for c in IMMUTABLE)})
    BEGIN SELECT RAISE(ABORT, 'contract version is active and immutable: publish a new version'); END""",
    """CREATE TRIGGER contract_active_delete BEFORE DELETE ON contract
    FOR EACH ROW WHEN OLD.status = 'active'
    BEGIN SELECT RAISE(ABORT, 'contract version is active and immutable: publish a new version'); END""",
)

# Tables the app may DELETE from: lineage is rebuilt from the code on every refresh.
APP_DELETE = ("lineage_edge",)

PG_ROLES = """
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'pactline_app') THEN
        CREATE ROLE pactline_app NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'pactline_readonly') THEN
        CREATE ROLE pactline_readonly NOLOGIN;
    END IF;
END $$;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO pactline_app, pactline_readonly;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM pactline_app, pactline_readonly;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA public TO pactline_app;
GRANT DELETE ON {delete} TO pactline_app;
REVOKE INSERT, UPDATE ON alembic_version FROM pactline_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO pactline_app;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO pactline_readonly;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE ON TABLES TO pactline_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO pactline_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO pactline_readonly;
"""


def _immutability_trigger() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(PG_TRIGGER)
    else:
        for statement in SQLITE_TRIGGERS:
            op.execute(statement)


def _roles_and_grants() -> None:
    """Roles are created without a login; `pactline db upgrade` gives them their passwords."""
    op.execute(PG_ROLES.format(delete=", ".join(APP_DELETE)))


def upgrade() -> None:
    op.create_table(
        "data_product",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("domain", sa.String(length=200), nullable=True),
        sa.Column("owner", sa.String(length=200), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_data_product")),
        sa.UniqueConstraint("name", name=op.f("uq_data_product_name")),
    )
    op.create_table(
        "incident",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("fingerprint", sa.String(length=16), nullable=False),
        sa.Column("asset_key", sa.String(length=300), nullable=False),
        sa.Column("rule_key", sa.String(length=300), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("severity", sa.String(length=10), nullable=False),
        sa.Column("status", sa.String(length=15), nullable=False),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("occurrences", sa.Integer(), nullable=False),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("root_cause", sa.Text(), nullable=True),
        sa.Column("ai_summary", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=True),
        sa.Column("ai_model", sa.String(length=100), nullable=True),
        sa.Column("ai_generated_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "severity IN ('critical', 'high', 'medium', 'low')", name=op.f("ck_incident_severity")
        ),
        sa.CheckConstraint(
            "status <> 'resolved' OR resolved_at IS NOT NULL", name=op.f("ck_incident_resolved_at")
        ),
        sa.CheckConstraint(
            "status = 'open' OR acknowledged_at IS NOT NULL OR resolved_at IS NOT NULL",
            name=op.f("ck_incident_lifecycle"),
        ),
        sa.CheckConstraint("status IN ('open', 'acknowledged', 'resolved')", name=op.f("ck_incident_status")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_incident")),
    )
    op.create_index("ix_incident_status_opened", "incident", ["status", "opened_at"], unique=False)
    op.create_index(
        "uq_incident_open_fingerprint",
        "incident",
        ["fingerprint"],
        unique=True,
        postgresql_where=sa.text("status <> 'resolved'"),
        sqlite_where=sa.text("status <> 'resolved'"),
    )

    op.create_table(
        "lineage_edge",
        sa.Column("upstream_asset", sa.String(length=300), nullable=False),
        sa.Column("downstream_asset", sa.String(length=300), nullable=False),
        sa.Column("via", sa.String(length=10), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("via IN ('dagster', 'dbt')", name=op.f("ck_lineage_edge_via")),
        sa.PrimaryKeyConstraint("upstream_asset", "downstream_asset", name=op.f("pk_lineage_edge")),
    )
    op.create_table(
        "alert",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("incident_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("channel", sa.String(length=50), nullable=False),
        sa.Column("status", sa.String(length=15), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.CheckConstraint("status IN ('sent', 'failed', 'suppressed')", name=op.f("ck_alert_status")),
        sa.ForeignKeyConstraint(["incident_id"], ["incident.id"], name=op.f("fk_alert_incident_id_incident")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_alert")),
    )
    op.create_table(
        "contract",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("data_product_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True),
        sa.Column("odcs_id", sa.String(length=200), nullable=False),
        sa.Column("version", sa.String(length=50), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("yaml", sa.Text(), nullable=False),
        sa.Column("checksum", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=200), nullable=True),
        sa.CheckConstraint(
            "status IN ('draft', 'active', 'deprecated', 'retired', 'proposed')",
            name=op.f("ck_contract_status"),
        ),
        sa.CheckConstraint("length(checksum) = 64", name=op.f("ck_contract_checksum")),
        sa.ForeignKeyConstraint(
            ["data_product_id"], ["data_product.id"], name=op.f("fk_contract_data_product_id_data_product")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_contract")),
        sa.UniqueConstraint("odcs_id", "version", name="uq_contract_version"),
    )
    op.create_table(
        "contract_change",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("contract_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("from_version", sa.String(length=50), nullable=False),
        sa.Column("to_version", sa.String(length=50), nullable=False),
        sa.Column("classification", sa.String(length=20), nullable=False),
        sa.Column("diff", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column("source_ref", sa.String(length=200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "classification IN ('breaking', 'non_breaking')", name=op.f("ck_contract_change_classification")
        ),
        sa.ForeignKeyConstraint(
            ["contract_id"], ["contract.id"], name=op.f("fk_contract_change_contract_id_contract")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_contract_change")),
    )
    op.create_table(
        "contract_rule",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("contract_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("rule_key", sa.String(length=300), nullable=False),
        sa.Column("object_name", sa.String(length=200), nullable=False),
        sa.Column("column_name", sa.String(length=200), nullable=True),
        sa.Column("rule_type", sa.String(length=50), nullable=False),
        sa.Column("severity", sa.String(length=10), nullable=False),
        sa.Column("dimension", sa.String(length=50), nullable=True),
        sa.Column("params", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=True),
        sa.CheckConstraint(
            "severity IN ('error', 'warning', 'info')", name=op.f("ck_contract_rule_severity")
        ),
        sa.ForeignKeyConstraint(
            ["contract_id"], ["contract.id"], name=op.f("fk_contract_rule_contract_id_contract")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_contract_rule")),
        sa.UniqueConstraint("contract_id", "rule_key", name="uq_contract_rule_key"),
    )
    op.create_table(
        "pipeline_run",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("orchestrator_run_id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("asset_key", sa.String(length=300), nullable=False),
        sa.Column("object_name", sa.String(length=200), nullable=False),
        sa.Column("partition_key", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("rows_in", sa.BigInteger(), nullable=False),
        sa.Column("rows_valid", sa.BigInteger(), nullable=False),
        sa.Column("rows_quarantined", sa.BigInteger(), nullable=False),
        sa.Column("rows_deduplicated", sa.BigInteger(), nullable=False),
        sa.Column("rows_warned", sa.BigInteger(), nullable=False),
        sa.Column("duration_s", sa.Float(), nullable=False),
        sa.Column("code_version", sa.String(length=50), nullable=False),
        sa.Column("contract_odcs_id", sa.String(length=200), nullable=False),
        sa.Column("contract_version", sa.String(length=50), nullable=False),
        sa.Column("contract_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True),
        sa.CheckConstraint(
            "kind IN ('load', 'replay', 'gold_check', 'check')", name=op.f("ck_pipeline_run_kind")
        ),
        sa.CheckConstraint(
            "status <> 'succeeded' OR rows_in = rows_valid + rows_quarantined + rows_deduplicated",
            name=op.f("ck_pipeline_run_reconciled"),
        ),
        sa.CheckConstraint(
            "status <> 'succeeded' OR rows_warned <= rows_valid", name=op.f("ck_pipeline_run_warned")
        ),
        sa.CheckConstraint(
            "status IN ('succeeded', 'blocked', 'no_delivery', 'nothing_to_replay', 'failed')",
            name=op.f("ck_pipeline_run_status"),
        ),
        sa.ForeignKeyConstraint(
            ["contract_id"], ["contract.id"], name=op.f("fk_pipeline_run_contract_id_contract")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pipeline_run")),
    )
    op.create_index(
        "ix_pipeline_run_asset_started", "pipeline_run", ["asset_key", "started_at"], unique=False
    )
    op.create_index("ix_pipeline_run_orchestrator", "pipeline_run", ["orchestrator_run_id"], unique=False)

    op.create_table(
        "check_result",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("run_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("rule_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True),
        sa.Column("check_kind", sa.String(length=20), nullable=False),
        sa.Column("check_key", sa.String(length=300), nullable=False),
        sa.Column("severity", sa.String(length=10), nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=True),
        sa.Column("failed_rows", sa.BigInteger(), nullable=True),
        sa.Column("observed", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column("threshold", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("evaluated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "check_kind IN ('schema', 'rule', 'dataset', 'sla', 'reconciliation')",
            name=op.f("ck_check_result_kind"),
        ),
        sa.CheckConstraint("severity IN ('error', 'warning', 'info')", name=op.f("ck_check_result_severity")),
        sa.ForeignKeyConstraint(
            ["rule_id"], ["contract_rule.id"], name=op.f("fk_check_result_rule_id_contract_rule")
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], ["pipeline_run.id"], name=op.f("fk_check_result_run_id_pipeline_run")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_check_result")),
    )
    op.create_index("ix_check_result_run", "check_result", ["run_id"], unique=False)

    op.create_table(
        "metric_observation",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("asset_key", sa.String(length=300), nullable=False),
        sa.Column("metric", sa.String(length=100), nullable=False),
        sa.Column("value", sa.Float(), nullable=False),
        sa.Column("run_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id"], ["pipeline_run.id"], name=op.f("fk_metric_observation_run_id_pipeline_run")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_metric_observation")),
    )
    op.create_index(
        "ix_metric_asset_metric_at",
        "metric_observation",
        ["asset_key", "metric", "observed_at"],
        unique=False,
    )

    op.create_table(
        "quarantine_batch",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("run_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("table_ref", sa.String(length=200), nullable=False),
        sa.Column("batch_id", sa.String(length=128), nullable=False),
        sa.Column("row_count", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("replay_run_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('open', 'replayed', 'discarded', 'cleared')", name=op.f("ck_quarantine_batch_status")
        ),
        sa.ForeignKeyConstraint(
            ["replay_run_id"],
            ["pipeline_run.id"],
            name=op.f("fk_quarantine_batch_replay_run_id_pipeline_run"),
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], ["pipeline_run.id"], name=op.f("fk_quarantine_batch_run_id_pipeline_run")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_quarantine_batch")),
        sa.UniqueConstraint("table_ref", "batch_id", name="uq_quarantine_batch"),
    )
    op.create_table(
        "incident_event",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("incident_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("event_type", sa.String(length=20), nullable=False),
        sa.Column("run_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True),
        sa.Column("check_result_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True),
        sa.Column("actor", sa.String(length=200), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("detail", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=True),
        sa.CheckConstraint(
            "event_type IN ('opened', 'recurred', 'passed_again', 'acknowledged', 'resolved', 'auto_resolved', 'note')",
            name=op.f("ck_incident_event_event_type"),
        ),
        sa.ForeignKeyConstraint(
            ["check_result_id"],
            ["check_result.id"],
            name=op.f("fk_incident_event_check_result_id_check_result"),
        ),
        sa.ForeignKeyConstraint(
            ["incident_id"], ["incident.id"], name=op.f("fk_incident_event_incident_id_incident")
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], ["pipeline_run.id"], name=op.f("fk_incident_event_run_id_pipeline_run")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_incident_event")),
    )
    op.create_index("ix_incident_event_incident", "incident_event", ["incident_id"], unique=False)

    _immutability_trigger()
    if op.get_bind().dialect.name == "postgresql":
        _roles_and_grants()


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS contract_immutable ON contract")
        op.execute("DROP FUNCTION IF EXISTS pactline_contract_immutable()")
    else:
        op.execute("DROP TRIGGER IF EXISTS contract_immutable")
        op.execute("DROP TRIGGER IF EXISTS contract_active_delete")
    op.drop_table("incident_event")
    op.drop_table("quarantine_batch")
    op.drop_table("metric_observation")
    op.drop_table("check_result")
    op.drop_table("pipeline_run")
    op.drop_table("contract_rule")
    op.drop_table("contract_change")
    op.drop_table("contract")
    op.drop_table("alert")
    op.drop_table("lineage_edge")
    op.drop_table("incident")
    op.drop_table("data_product")
