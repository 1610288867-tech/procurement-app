"""契约收口：快照结构版本、会签选择事实与 SKIPPED 清理。

Revision ID: a1b2c3d4e5f6
Revises: c9d8e7f6a5b4
Create Date: 2026-12-14
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a1b2c3d4e5f6"
down_revision = "c9d8e7f6a5b4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("approval_flows", "decision_records"):
        op.add_column(
            table,
            sa.Column(
                "policy_snapshot_schema_version",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("1"),
            ),
        )
        op.create_check_constraint(
            f"ck_{'flow' if table == 'approval_flows' else 'decision'}_snapshot_schema_version",
            table,
            "policy_snapshot_schema_version >= 1",
        )

    op.add_column(
        "approval_flows",
        sa.Column("approver_selection", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.execute("ALTER TABLE approval_tasks DROP CONSTRAINT ck_task_status_known")
    op.create_check_constraint(
        "ck_task_status_known",
        "approval_tasks",
        "status IN ('PENDING', 'APPROVED', 'REJECTED', 'CANCELLED')",
    )


def downgrade() -> None:
    op.execute("ALTER TABLE approval_tasks DROP CONSTRAINT ck_task_status_known")
    op.create_check_constraint(
        "ck_task_status_known",
        "approval_tasks",
        "status IN ('PENDING', 'APPROVED', 'REJECTED', 'SKIPPED', 'CANCELLED')",
    )
    op.drop_column("approval_flows", "approver_selection")
    op.drop_constraint(
        "ck_decision_snapshot_schema_version", "decision_records", type_="check"
    )
    op.drop_column("decision_records", "policy_snapshot_schema_version")
    op.drop_constraint(
        "ck_flow_snapshot_schema_version", "approval_flows", type_="check"
    )
    op.drop_column("approval_flows", "policy_snapshot_schema_version")
