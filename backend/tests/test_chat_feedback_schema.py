"""chat_feedback 的 ORM 声明必须落进真实数据库结构。"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.database import SessionFactory

pytestmark = pytest.mark.integration


async def test_chat_feedback_foreign_keys_match_orm() -> None:
    async with SessionFactory() as session:
        rows = (
            await session.execute(
                text(
                    "select rc.constraint_name, rc.delete_rule, c.convalidated "
                    "from information_schema.referential_constraints rc "
                    "join pg_constraint c on c.conname = rc.constraint_name "
                    "where rc.constraint_name in "
                    "('fk_chat_feedback_message_id_chat_messages', "
                    "'fk_chat_feedback_user_id_users') "
                    "order by rc.constraint_name"
                )
            )
        ).all()

    assert rows == [
        ("fk_chat_feedback_message_id_chat_messages", "CASCADE", False),
        ("fk_chat_feedback_user_id_users", "RESTRICT", False),
    ]
