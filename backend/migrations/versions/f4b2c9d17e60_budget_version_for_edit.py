"""budgets.version for 管理员修改预算总额（阶段 6 收尾）

Revision ID: f4b2c9d17e60
Revises: d8a4e71c2f36
Create Date: 2026-11-03 21:40:00.000000

给预算加一列乐观锁版本。

为什么需要它：改总额与预留/付款是两条会并发的路径。没有版本时，两个管理员
同时改总额是"后写的赢"，而先写的人以为自己改成功了；更糟的是，其中一次
可能把总额改到低于 `amount_reserved + amount_spent`（数据库 CHECK 会拦，
但那已经是第三个请求才发现的错误）。

条件更新的写法在仓库层：`WHERE id = ? AND version = ? AND :new_total >=
amount_reserved + amount_spent`。**不改任何历史行**：`server_default='1'`
让存量行全部从版本 1 开始。
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f4b2c9d17e60"
down_revision: Union[str, Sequence[str], None] = "d8a4e71c2f36"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "budgets",
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("budgets", "version")
