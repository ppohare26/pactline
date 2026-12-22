"""Anomaly checks (Stage 9, FR-16): `anomaly` is a check kind.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-21
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = "check_kind IN ('schema', 'rule', 'dataset', 'sla', 'reconciliation')"
NEW = "check_kind IN ('schema', 'rule', 'dataset', 'sla', 'reconciliation', 'anomaly')"


def upgrade() -> None:
    with op.batch_alter_table("check_result") as batch:
        batch.drop_constraint(op.f("ck_check_result_kind"), type_="check")
        batch.create_check_constraint(op.f("ck_check_result_kind"), NEW)
    # Undo the downgrade's mapping below, so a downgrade and upgrade lose nothing.
    op.execute(
        "UPDATE check_result SET check_kind = 'anomaly' WHERE check_kind = 'dataset' AND check_key LIKE 'anomaly:%'"
    )


def downgrade() -> None:
    # 0002 has no `anomaly` kind: keep the rows as dataset checks; the key keeps its `anomaly:` prefix.
    op.execute("UPDATE check_result SET check_kind = 'dataset' WHERE check_kind = 'anomaly'")
    with op.batch_alter_table("check_result") as batch:
        batch.drop_constraint(op.f("ck_check_result_kind"), type_="check")
        batch.create_check_constraint(op.f("ck_check_result_kind"), OLD)
