"""approval_tasks.clause_key for M15 (运行时条款锚点)

Revision ID: e8f2b7a10c43
Revises: c4a9e2f17b83
Create Date: 2026-10-18 20:10:00.000000

给"这一级审批在落实哪条制度"一个运行时锚点。三条与 schema 直接相关的决定：

1. **可空、不回填存量**。历史单据在提交时还没有这个概念，硬编一个 `clause_key`
   等于伪造归因；偏差报告只判"有锚点"的那部分，没锚点的行按"无从判定"跳过。
2. **不加外键**。锚点指向的是 `clauses.clause_key`（业务键），不是某一版的 `id` ——
   条款会换版，而"这一级是为哪条规定走的"不随换版改变。
3. **形状校验不在数据库做**。`clause_key` 的合法形状由 `domain/clause.py` 的
   `clause_key_is_valid` 定义、保存策略时校验；这里只保证长度上限对齐 String(64)。
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e8f2b7a10c43"
down_revision: Union[str, Sequence[str], None] = "c4a9e2f17b83"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "approval_tasks",
        sa.Column("clause_key", sa.String(length=64), nullable=True),
    )
    op.create_index("ix_tasks_clause_key", "approval_tasks", ["clause_key"])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_tasks_clause_key", table_name="approval_tasks")
    op.drop_column("approval_tasks", "clause_key")
