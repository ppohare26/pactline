"""Alert sending (Stage 8, FR-19): `logged` status, channel check, event type and creation time.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-21
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("alert") as batch:
        batch.drop_constraint(op.f("ck_alert_status"), type_="check")
        batch.add_column(sa.Column("event_type", sa.String(length=20), nullable=True))
        batch.add_column(
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            )
        )
        batch.create_check_constraint(
            op.f("ck_alert_status"), "status IN ('logged', 'sent', 'failed', 'suppressed')"
        )
        batch.create_check_constraint(op.f("ck_alert_channel"), "channel IN ('log', 'slack', 'discord')")
        batch.create_index(op.f("ix_alert_incident_id"), ["incident_id"])
        batch.create_index(op.f("ix_alert_created_at"), ["created_at"])
    with op.batch_alter_table("alert") as batch:  # the default only served existing rows
        batch.alter_column("created_at", server_default=None, existing_type=sa.DateTime(timezone=True))
    # Undo the downgrade's mapping below, so a downgrade and upgrade lose nothing.
    op.execute("UPDATE alert SET status = 'logged' WHERE status = 'sent' AND channel = 'log'")


def downgrade() -> None:
    # 0001 has no `logged` status: keep the rows as sent to the log channel (D-031).
    op.execute("UPDATE alert SET status = 'sent' WHERE status = 'logged'")
    with op.batch_alter_table("alert") as batch:
        batch.drop_index(op.f("ix_alert_created_at"))
        batch.drop_index(op.f("ix_alert_incident_id"))
        batch.drop_constraint(op.f("ck_alert_channel"), type_="check")
        batch.drop_constraint(op.f("ck_alert_status"), type_="check")
        batch.drop_column("created_at")
        batch.drop_column("event_type")
        batch.create_check_constraint(op.f("ck_alert_status"), "status IN ('sent', 'failed', 'suppressed')")
