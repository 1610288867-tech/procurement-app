"""幂等表按状态清理的支撑索引 + 完成行保留期（2B.3 / #27）

Revision ID: a9c1d2e3f4b5
Revises: c3d8f4e5a6b7
Create Date: 2026-12-22

`purge_stale_in_progress` 每次都按 `status = 'IN_PROGRESS' AND created_at < ?`
扫全表（46 张迁移里只有 `(actor_id, scope, key)` 唯一索引可用）；
2B.3 起巡检还会按同样形状清 COMPLETED 行，索引不再是可选项。
复合 `(status, created_at)` 两把清理共用；不加开关、不分列建
（单列 status 区分度只有 3 个值，单独建没有意义）。
"""

from collections.abc import Sequence

from alembic import op

revision: str = "a9c1d2e3f4b5"
down_revision: str | Sequence[str] | None = "c3d8f4e5a6b7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_idempotency_status_created_at",
        "idempotency_records",
        ["status", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_idempotency_status_created_at", table_name="idempotency_records")
