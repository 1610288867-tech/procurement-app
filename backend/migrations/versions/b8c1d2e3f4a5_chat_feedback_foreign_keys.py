"""为 chat_feedback 补齐消息和用户外键（H-008 结构返修）。

当前开发库存在 10 条历史孤立反馈；为遵守“先盘点、不擅自清理”，本迁移用
`NOT VALID` 建约束。新写入立即受外键保护，旧数据在用户确认清理口径后
才能单独执行 `VALIDATE CONSTRAINT`。
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "b8c1d2e3f4a5"
down_revision: str | Sequence[str] | None = "c2d3e4f5a6b7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE chat_feedback ADD CONSTRAINT "
        "fk_chat_feedback_message_id_chat_messages FOREIGN KEY (message_id) "
        "REFERENCES chat_messages (id) ON DELETE CASCADE NOT VALID"
    )
    op.execute(
        "ALTER TABLE chat_feedback ADD CONSTRAINT "
        "fk_chat_feedback_user_id_users FOREIGN KEY (user_id) "
        "REFERENCES users (id) ON DELETE RESTRICT NOT VALID"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE chat_feedback DROP CONSTRAINT "
        "fk_chat_feedback_user_id_users"
    )
    op.execute(
        "ALTER TABLE chat_feedback DROP CONSTRAINT "
        "fk_chat_feedback_message_id_chat_messages"
    )
