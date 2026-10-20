"""rate limit shared store for M17.5

两张表：事件（只追加）+ 租约（原子闸门）。为什么不用 Redis 见 DECISIONS 第九节。

Revision ID: b7f19c3d5e21
Revises: a17c40f8b26e
Create Date: 2026-10-20
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b7f19c3d5e21"
down_revision: str | None = "a17c40f8b26e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "rate_limit_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("bucket", sa.String(length=32), nullable=False),
        sa.Column("subject", sa.String(length=128), nullable=False),
        sa.Column("amount", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("amount >= 0", name="ck_rate_limit_amount_non_negative"),
        sa.PrimaryKeyConstraint("id"),
    )
    # 查询都是 (bucket, subject, occurred_at > …)：三列一棵索引全覆盖，
    # DESC 让"取最近"也不需要额外排序
    op.create_index(
        "ix_rate_limit_events_lookup",
        "rate_limit_events",
        ["bucket", "subject", sa.text("occurred_at DESC")],
    )

    op.create_table(
        "rate_limit_leases",
        sa.Column("bucket", sa.String(length=32), nullable=False),
        sa.Column("subject", sa.String(length=128), nullable=False),
        sa.Column(
            "last_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("bucket", "subject"),
    )


def downgrade() -> None:
    op.drop_table("rate_limit_leases")
    op.drop_index("ix_rate_limit_events_lookup", table_name="rate_limit_events")
    op.drop_table("rate_limit_events")
