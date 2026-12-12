"""H-008 回答反馈与坏例池的 API 边界（TDD 先行）。

验收口径：
- 用户只能评价自己会话里的助手回答（越权 404）；
- 同一用户对同一消息只有一个有效反馈，重复评价是覆盖，不是新增；
- 评价不修改回答或业务数据；
- 管理端只看到差评坏例，且能按会话筛选。
"""

from __future__ import annotations

import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, text

from app.database import SessionFactory
from app.infrastructure.records.knowledge import ChatMessageRecord, ChatSessionRecord
from app.main import app
from tests.conftest import UserFactory, login_as

pytestmark = pytest.mark.integration


async def _make_message(
    *,
    user_id: uuid.UUID,
    role: str,
) -> uuid.UUID:
    async with SessionFactory() as session:
        chat = ChatSessionRecord(user_id=user_id, title="H-008 反馈测试")
        session.add(chat)
        await session.flush()
        message = ChatMessageRecord(
            session_id=chat.id,
            role=role,
            content="这是待评价的回答" if role == "ASSISTANT" else "这是什么规定？",
            seq=1,
            used_model=False,
        )
        session.add(message)
        await session.commit()
        return message.id


async def _delete_sessions(user_ids: list[uuid.UUID]) -> None:
    async with SessionFactory() as session:
        ids = (
            await session.scalars(
                select(ChatSessionRecord.id).where(
                    ChatSessionRecord.user_id.in_(user_ids)
                )
            )
        ).all()
        await session.execute(
            delete(ChatMessageRecord).where(
                ChatMessageRecord.session_id.in_(ids)
            )
        )
        await session.execute(
            delete(ChatSessionRecord).where(ChatSessionRecord.id.in_(ids))
        )
        await session.commit()


async def _feedback(
    client: AsyncClient,
    message_id: uuid.UUID,
    *,
    rating: int,
    comment: str | None = None,
) -> dict:
    response = await client.post(
        f"/api/v1/chat/messages/{message_id}/feedback",
        json={"rating": rating, "comment": comment},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def test_owner_can_rate_once_and_change_effective_feedback(
    user_factory: UserFactory,
) -> None:
    owner = await user_factory(roles=["REQUESTER"])
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    await login_as(client, owner)
    message_id = await _make_message(user_id=owner.id, role="ASSISTANT")
    try:
        first = await _feedback(
            client, message_id, rating=-1, comment="引用没有支撑"
        )
        assert first["rating"] == -1

        second = await _feedback(client, message_id, rating=1)
        assert second["rating"] == 1

        async with SessionFactory() as session:
            rows = (
                await session.execute(
                    text(
                        "select rating, comment from chat_feedback "
                        "where message_id = :mid"
                    ),
                    {"mid": message_id},
                )
            ).all()
        assert rows == [(1, None)]
    finally:
        await client.aclose()
        await _delete_sessions([owner.id])


async def test_other_user_and_non_assistant_are_404(
    user_factory: UserFactory,
) -> None:
    owner = await user_factory(roles=["REQUESTER"])
    other = await user_factory(roles=["FINANCE"])
    message_id = await _make_message(user_id=owner.id, role="ASSISTANT")
    user_message_id = await _make_message(
        user_id=owner.id, role="USER"
    )
    try:
        client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        await login_as(client, other)
        response = await client.post(
            f"/api/v1/chat/messages/{message_id}/feedback",
            json={"rating": -1},
        )
        assert response.status_code == 404
        await client.aclose()

        client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        await login_as(client, owner)
        response = await client.post(
            f"/api/v1/chat/messages/{user_message_id}/feedback",
            json={"rating": -1},
        )
        assert response.status_code == 404
        await client.aclose()
    finally:
        await _delete_sessions([owner.id])


async def test_admin_bad_cases_lists_negative_only_and_filters_by_session(
    user_factory: UserFactory,
) -> None:
    owner = await user_factory(roles=["REQUESTER"])
    session_id = await _make_message(user_id=owner.id, role="ASSISTANT")
    admin = await user_factory(roles=["ADMIN"])
    try:
        async with SessionFactory() as session:
            chat_id = (
                await session.scalar(
                    select(ChatMessageRecord.session_id).where(
                        ChatMessageRecord.id == session_id
                    )
                )
            )
        client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        await login_as(client, owner)
        await _feedback(client, session_id, rating=-1, comment="引用错了")
        await client.aclose()

        admin_client = AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        )
        await login_as(admin_client, admin)
        response = await admin_client.get("/api/v1/admin/chat/bad-cases")
        assert response.status_code == 200, response.text
        rows = response.json()["items"]
        assert any(row["message_id"] == str(session_id) for row in rows)
        assert all(row["rating"] == -1 for row in rows)

        filtered = await admin_client.get(
            f"/api/v1/admin/chat/bad-cases?session_id={chat_id}"
        )
        assert filtered.status_code == 200, filtered.text
        assert [row["message_id"] for row in filtered.json()["items"]] == [
            str(session_id)
        ]
        await admin_client.aclose()
    finally:
        await _delete_sessions([owner.id])
