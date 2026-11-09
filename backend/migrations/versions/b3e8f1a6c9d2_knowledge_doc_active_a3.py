"""knowledge_docs.active / archive_reason / archived_at（批次 A3）

Revision ID: b3e8f1a6c9d2
Revises: a7c1d9e4b2f0
Create Date: 2026-11-09 22:50:00.000000

知识库文档的“停用/归档”是**不删原文、只退出检索**：

    status        处理到哪一步（PENDING / READY / FAILED）
    active        现在用不用（True / False）
    archive_reason / archived_at   停用原因与时间（恢复时清空）

不新增 `ARCHIVED` 状态：状态机已经有三档，再塞一个会让
“已就绪但停用”和“处理失败”混在一起。检索侧只加 `active IS TRUE` 过滤。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b3e8f1a6c9d2"
down_revision: str | Sequence[str] | None = "a7c1d9e4b2f0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "knowledge_docs",
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )
    op.add_column(
        "knowledge_docs",
        sa.Column("archive_reason", sa.String(length=200), nullable=True),
    )
    op.add_column(
        "knowledge_docs",
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("knowledge_docs", "archived_at")
    op.drop_column("knowledge_docs", "archive_reason")
    op.drop_column("knowledge_docs", "active")
