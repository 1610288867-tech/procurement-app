"""回答类型（answer_type）的迁移与落库（2C.6 / #35 + E6，2026-12-22）。

    1. 迁移 b5d6e7f8a9c0 升降级往返：列随 upgrade 加上、随 downgrade 撤掉；
    2. 落库 → 指标面板按类型统计的完整链路。
"""

from __future__ import annotations

import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select, text

from app.database import SessionFactory
from app.domain.ai_metrics import build_ai_metrics
from app.infrastructure.records.auth import UserRecord
from app.infrastructure.records.knowledge import ChatMessageRecord
from app.infrastructure.repositories.knowledge_repo import KnowledgeRepository

pytestmark = pytest.mark.integration

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _alembic(*args: str) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_DIR,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, f"alembic {' '.join(args)} 失败：\n{result.stderr}"


async def _column_exists() -> bool:
    async with SessionFactory() as session:
        rows = (
            await session.execute(
                text(
                    "select 1 from information_schema.columns "
                    "where table_name = 'chat_messages' and column_name = 'answer_type'"
                )
            )
        ).all()
        await session.commit()
    return bool(rows)


async def test_answer_type_migration_roundtrip() -> None:
    """确认 head 已建列，并用离线 SQL 校验指定版本的升降级成对可逆。

    不直接对共享库执行 `downgrade -1`：回退会删掉 `chat_messages.answer_type`
    列及其既有数据；断言失败还会把共享库留在半截版本。
    """
    _alembic("upgrade", "head")
    assert await _column_exists(), "upgrade head 之后 answer_type 列必须存在"

    up = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "a9c1d2e3f4b5:b5d6e7f8a9c0", "--sql"],
        cwd=BACKEND_DIR,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert up.returncode == 0, f"alembic upgrade --sql 失败：\n{up.stderr}"
    assert "ADD COLUMN answer_type VARCHAR(16)" in up.stdout
    assert "ck_chat_messages_answer_type_known" in up.stdout

    down = subprocess.run(
        [sys.executable, "-m", "alembic", "downgrade", "b5d6e7f8a9c0:a9c1d2e3f4b5", "--sql"],
        cwd=BACKEND_DIR,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert down.returncode == 0, f"alembic downgrade --sql 失败：\n{down.stderr}"
    assert "DROP CONSTRAINT ck_chat_messages_answer_type_known" in down.stdout
    assert "DROP COLUMN answer_type" in down.stdout


async def test_answer_type_roundtrip_to_metrics_panel() -> None:
    """append_message 带 answer_type 落库 → 指标按类型计数（闲聊不再算拒答）。"""
    async with SessionFactory() as session:
        user = UserRecord(
            username=f"t-atype-{uuid.uuid4().hex[:10]}",
            password_hash="x",
            full_name="回答类型测试",
            department_id=None,
            active=False,
        )
        session.add(user)
        await session.flush()
        repo = KnowledgeRepository(session)
        chat_session = await repo.create_session(user_id=user.id, title="回答类型测试")
        await repo.append_message(
            session_id=chat_session.id,
            role="ASSISTANT",
            content="您好，我是采购助手",
            seq=await repo.next_seq(chat_session.id),
            used_model=False,
            answer_type="SMALLTALK",
        )
        await repo.append_message(
            session_id=chat_session.id,
            role="ASSISTANT",
            content="制度中没有找到相关规定",
            seq=await repo.next_seq(chat_session.id),
            used_model=False,
            answer_type="REFUSAL",
        )
        rows = (
            await session.execute(
                select(ChatMessageRecord).where(
                    ChatMessageRecord.session_id == chat_session.id
                )
            )
        ).scalars().all()
        user_id = user.id
        await session.commit()

    try:
        chat_rows = [
            {
                "content": row.content,
                "used_model": row.used_model,
                "answer_type": row.answer_type,
            }
            for row in rows
        ]
        body = build_ai_metrics(chat_rows=chat_rows, agent_rows=[])
        assert body["chat"]["refusals"] == 1, (
            "闲聊不算拒答（修复前 used_model=False 一刀切）"
        )
        types = {item["key"]: item["count"] for item in body["chat"]["answer_types"]}
        assert types.get("SMALLTALK") == 1
        assert types.get("REFUSAL") == 1
    finally:
        async with SessionFactory() as session:
            from sqlalchemy import delete

            await session.execute(
                text(
                    "delete from chat_messages where session_id in "
                    "(select id from chat_sessions where user_id = :uid)"
                ),
                {"uid": str(user_id)},
            )
            await session.execute(
                text("delete from chat_sessions where user_id = :uid"),
                {"uid": str(user_id)},
            )
            await session.execute(
                delete(UserRecord).where(UserRecord.id == user_id)
            )
            await session.commit()
