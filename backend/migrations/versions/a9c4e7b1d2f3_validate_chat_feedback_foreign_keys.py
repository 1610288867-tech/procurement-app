"""校验 chat_feedback 的两条外键（NOT VALID → VALID）。

b8c1d2e3f4a5 因当时存在 10 条历史孤立反馈，用 `NOT VALID` 建了外键：
新写入受保护，旧数据待清理口径确认。孤立数据随后在测试数据清理时处理，
本迁移把两条约束补成已验证 —— 否则在**干净库**（CI、新机器、干净环境验收）
上约束永远处于 `NOT VALID`，而 `test_chat_feedback_schema` 断言 `convalidated`
为真，必红（本机绿只是因为手工执行过 VALIDATE）。

`VALIDATE CONSTRAINT` 会全表扫描核对既有行；若真有孤立行，迁移在此失败
并报出问题行 —— 这是**有意**的：暴露数据问题，而不是让约束永远假装已验证。
干净库与新库没有任何行，瞬时完成。
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "a9c4e7b1d2f3"
down_revision: str | Sequence[str] | None = "f5a7b8c9d0e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE chat_feedback VALIDATE CONSTRAINT "
        "fk_chat_feedback_message_id_chat_messages"
    )
    op.execute(
        "ALTER TABLE chat_feedback VALIDATE CONSTRAINT fk_chat_feedback_user_id_users"
    )


def downgrade() -> None:
    # NOT VALID 无法从已验证状态"降"回去（VALIDATE 不是可逆变换）；
    # 唯一反向是删掉重建为 NOT VALID，这里保持已验证状态直接空操作
    # 会让 alembic 认为降级无效果 —— 因此按 NOT VALID 语义重建约束。
    op.execute(
        "ALTER TABLE chat_feedback DROP CONSTRAINT "
        "fk_chat_feedback_message_id_chat_messages"
    )
    op.execute(
        "ALTER TABLE chat_feedback ADD CONSTRAINT "
        "fk_chat_feedback_message_id_chat_messages FOREIGN KEY (message_id) "
        "REFERENCES chat_messages (id) ON DELETE CASCADE NOT VALID"
    )
    op.execute(
        "ALTER TABLE chat_feedback DROP CONSTRAINT fk_chat_feedback_user_id_users"
    )
    op.execute(
        "ALTER TABLE chat_feedback ADD CONSTRAINT "
        "fk_chat_feedback_user_id_users FOREIGN KEY (user_id) "
        "REFERENCES users (id) ON DELETE RESTRICT NOT VALID"
    )
