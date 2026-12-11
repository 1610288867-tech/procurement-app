"""approval event projection for policy deviations

Revision ID: b7e4c90d2a61
Revises: e6d1c8a4b7f9
Create Date: 2026-12-11 16:20:00.000000

阶段 5 的确定性读模型：审批事件刷新全局偏差证据卡；事件重放或旧事件不覆盖新快照。
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b7e4c90d2a61"
down_revision: Union[str, Sequence[str], None] = "e6d1c8a4b7f9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "policy_deviation_snapshots",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column(
            "payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column("source_event_id", sa.UUID(), nullable=False),
        sa.Column("source_event_seq", sa.Integer(), nullable=False),
        sa.Column("source_event_type", sa.String(length=48), nullable=False),
        sa.Column(
            "refreshed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("id = 1", name="ck_policy_projection_singleton"),
        sa.CheckConstraint(
            "source_event_seq >= 0", name="ck_policy_projection_seq"
        ),
        sa.CheckConstraint(
            "source_event_type <> ''", name="ck_policy_projection_event_type"
        ),
        sa.CheckConstraint(
            "jsonb_typeof(payload) = 'object'",
            name="ck_policy_projection_payload",
        ),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("policy_deviation_snapshots")
