"""circuit_breaker_state for shared breaker (P0, 2026-10-21)

Revision ID: c9d31e5a8f04
Revises: b7f19c3d5e21
Create Date: 2026-10-21

为什么要有这张表：进程内熔断计数在"重启"与"多实例"两种情况下都会失效，
而失效的表现是**熔断永远不打开**（看起来跟上游很稳一样）。状态必须有
跨进程可见的副本，见 `app/infrastructure/records/circuit_breaker.py` 的说明。
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "c9d31e5a8f04"
down_revision = "b7f19c3d5e21"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "circuit_breaker_state",
        sa.Column("key", sa.String(length=96), nullable=False),
        sa.Column("failures", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("probe_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint("failures >= 0", name="ck_breaker_failures_non_negative"),
        sa.PrimaryKeyConstraint("key"),
    )


def downgrade() -> None:
    op.drop_table("circuit_breaker_state")
