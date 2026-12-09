"""versioned clause anchors and decision records

Revision ID: e6d1c8a4b7f9
Revises: d7a1c2e3f4b5
Create Date: 2026-12-08 18:40:00.000000

阶段 1 给新审批任务补 `(clause_key, clause_version)` 二元锚点；
阶段 2 给提交事务追加决策快照。存量 `clause_version` 保持 NULL，
偏差报告按证据不足单列，不猜现行版本。
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e6d1c8a4b7f9"
down_revision: Union[str, Sequence[str], None] = "d7a1c2e3f4b5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "approval_tasks",
        sa.Column("clause_version", sa.Integer(), nullable=True),
    )
    op.create_index(
        "ix_tasks_clause_key_version",
        "approval_tasks",
        ["clause_key", "clause_version"],
    )
    op.create_table(
        "decision_records",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("request_id", sa.UUID(), nullable=False),
        sa.Column("policy_version", sa.Integer(), nullable=False),
        sa.Column("engine_version", sa.String(length=64), nullable=False),
        sa.Column(
            "input_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column(
            "policy_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column(
            "clause_snapshots",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "output_chain", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("engine_version <> ''", name="ck_decision_engine_version"),
        sa.CheckConstraint(
            "jsonb_typeof(clause_snapshots) = 'array'",
            name="ck_decision_clauses_array",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(input_snapshot) = 'object'",
            name="ck_decision_input_object",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(output_chain) = 'array'", name="ck_decision_output_array"
        ),
        sa.CheckConstraint(
            "jsonb_typeof(policy_snapshot) = 'object'",
            name="ck_decision_policy_object",
        ),
        sa.CheckConstraint("policy_version >= 1", name="ck_decision_policy_version"),
        sa.ForeignKeyConstraint(
            ["request_id"], ["purchase_requests.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("request_id", name="uq_decision_request"),
    )
    op.create_index("ix_decisions_created_at", "decision_records", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_decisions_created_at", table_name="decision_records")
    op.drop_table("decision_records")
    op.drop_index("ix_tasks_clause_key_version", table_name="approval_tasks")
    op.drop_column("approval_tasks", "clause_version")
