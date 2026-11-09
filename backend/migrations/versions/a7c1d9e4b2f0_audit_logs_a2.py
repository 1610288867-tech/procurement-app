"""audit_logs for 批次 A2（管理动作审计）

Revision ID: a7c1d9e4b2f0
Revises: c1f2a3b4d5e6
Create Date: 2026-11-09 21:30:00.000000

只追加的管理动作留痕。与现有两张表的边界：

    request_events   某张申请怎么变的（业务状态）
    denied_attempts  谁被拒了（403）
    audit_logs       管理员对配置/主数据做了什么（本表）

`actor_id` 不建外键：删账号不该抹掉"他当时改过什么"。
`before` / `after` 用 JSONB：不同动作的字段不同，拆列会让每加一个动作就要迁移。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "a7c1d9e4b2f0"
down_revision: str | Sequence[str] | None = "c1f2a3b4d5e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "audit_logs",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("actor_id", sa.UUID(), nullable=True),
        sa.Column("actor_role", sa.String(length=128), nullable=True),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("target_type", sa.String(length=32), nullable=False),
        sa.Column("target_id", sa.String(length=64), nullable=True),
        sa.Column("before", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("after", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_audit_logs_time", "audit_logs", ["occurred_at"])
    op.create_index(
        "ix_audit_logs_actor_time", "audit_logs", ["actor_id", "occurred_at"]
    )
    op.create_index(
        "ix_audit_logs_action_time", "audit_logs", ["action", "occurred_at"]
    )
    op.create_index(
        "ix_audit_logs_target", "audit_logs", ["target_type", "target_id"]
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_audit_logs_target", table_name="audit_logs")
    op.drop_index("ix_audit_logs_action_time", table_name="audit_logs")
    op.drop_index("ix_audit_logs_actor_time", table_name="audit_logs")
    op.drop_index("ix_audit_logs_time", table_name="audit_logs")
    op.drop_table("audit_logs")
