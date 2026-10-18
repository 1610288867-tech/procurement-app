"""denied_attempts for M14 (被拒尝试留痕)

Revision ID: c4a9e2f17b83
Revises: b3f7a1c95d20
Create Date: 2026-10-18 18:40:00.000000

被拒尝试（403）落库。设计理由写在 `app/infrastructure/records/audit.py` 文件头，
这里只重复两条与 schema 直接相关的：

1. **`actor_id` 不建外键**（见记录层说明）—— 删账号不该抹掉他的越权痕迹。
2. **两条索引都服务于"事后按人或按时间回看"**：
   `ix_denied_actor_time (actor_id, occurred_at DESC)` 查"这个人都撞过什么"，
   `ix_denied_time (occurred_at DESC)` 查"最近谁在撞"。
   没有 `request_id` 唯一约束：一次请求可能连撞两处，都该留下。
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4a9e2f17b83"
down_revision: Union[str, Sequence[str], None] = "b3f7a1c95d20"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "denied_attempts",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("actor_id", sa.UUID(), nullable=True),
        sa.Column("actor_role", sa.String(length=64), nullable=True),
        sa.Column("method", sa.String(length=16), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("detail", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_denied_actor_time",
        "denied_attempts",
        ["actor_id", sa.text("occurred_at DESC")],
    )
    op.create_index(
        "ix_denied_time", "denied_attempts", [sa.text("occurred_at DESC")]
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_denied_time", table_name="denied_attempts")
    op.drop_index("ix_denied_actor_time", table_name="denied_attempts")
    op.drop_table("denied_attempts")
