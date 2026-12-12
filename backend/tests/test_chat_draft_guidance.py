"""显式建单意图的确定性引导（I-03）。

验收口径：
- 一句建单请求先选品类，再逐项追问，不返回泛化制度介绍；
- 同一会话多轮补齐，字段由品类动态表单决定；
- 取消、错误品类、非法金额不产生草稿；
- 未确认前零业务写入；确认后仍走现有幂等与权限路径。
"""

from __future__ import annotations

import json
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, text

from app.config import get_settings
from app.database import SessionFactory
from app.infrastructure.records.auth import UserRecord
from app.infrastructure.records.catalog import PurchaseCategoryRecord
from app.infrastructure.records.purchase import PurchaseRequestRecord
from app.main import app
from tests.conftest import UserFactory, login_as

pytestmark = pytest.mark.integration


async def _client_for(
    user_factory: UserFactory, department_id: str
) -> tuple[AsyncClient, uuid.UUID]:
    account = await user_factory(
        roles=["REQUESTER"], department_id=uuid.UUID(department_id)
    )
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    await login_as(client, account)
    return client, account.id


async def _ask(client: AsyncClient, question: str, session_id: str | None = None) -> dict:
    events: list[dict] = []
    async with client.stream(
        "POST", "/api/v1/chat/stream", json={"question": question, "session_id": session_id}
    ) as response:
        assert response.status_code == 200, await response.aread()
        current = ""
        async for line in response.aiter_lines():
            if line.startswith("event:"):
                current = line[7:].strip()
            elif line.startswith("data:"):
                payload = json.loads(line[5:].strip())
                events.append({"event": current, **payload})
    assert events, "SSE 必须至少发出一帧"
    assert events[-1]["event"] == "done", events
    meta = next(item for item in events if item["event"] == "meta")
    answer = "".join(item["text"] for item in events if item["event"] == "delta")
    confirmations = [
        item["confirmation"] for item in events if item["event"] == "step" and item.get("confirmation")
    ]
    return {
        "session_id": meta["session_id"],
        "reason": meta["reason"],
        "answer": answer,
        "confirmation": confirmations[-1] if confirmations else None,
        "events": events,
    }


async def _cleanup_actor_data(actor_id: uuid.UUID, category_ids: list[uuid.UUID]) -> None:
    async with SessionFactory() as session:
        await session.execute(
            text("delete from chat_messages where session_id in (select id from chat_sessions where user_id = :uid)"),
            {"uid": actor_id},
        )
        await session.execute(
            text("delete from chat_sessions where user_id = :uid"),
            {"uid": actor_id},
        )
        await session.execute(
            delete(PurchaseRequestRecord).where(
                PurchaseRequestRecord.requester_id == actor_id
            )
        )
        if category_ids:
            await session.execute(
                delete(PurchaseCategoryRecord).where(
                    PurchaseCategoryRecord.id.in_(category_ids)
                )
            )
        await session.commit()


@pytest.fixture
async def draft_world(
    admin_client: AsyncClient,
    user_factory: UserFactory,
    monkeypatch: pytest.MonkeyPatch,
):
    """离线环境 + 两个不同动态表单的品类；结束只清本用例对象。"""
    monkeypatch.setenv("KNOWLEDGE_EMBEDDING_PROVIDER", "local")
    monkeypatch.setenv("KNOWLEDGE_LLM_BASE_URL", "")
    monkeypatch.setenv("KNOWLEDGE_LLM_API_KEY", "")
    monkeypatch.setenv("KNOWLEDGE_LLM_MODEL", "")
    get_settings.cache_clear()

    async with SessionFactory() as session:
        department_id = await session.scalar(
            select(UserRecord.department_id).where(UserRecord.username == "requester")
        )
    assert department_id is not None
    suffix = uuid.uuid4().hex[:8]
    purpose_category = (
        await admin_client.post(
            "/api/v1/admin/categories",
            json={
                "name": f"t-办公设备-{suffix}",
                "code": f"t-CAT-{suffix}-A",
                "form_schema": {
                    "type": "object",
                    "properties": {"purpose": {"type": "string"}},
                    "required": ["purpose"],
                },
                "approval_policy": {
                    "steps": [
                        {"order": 10, "role": "DEPT_MANAGER", "when": {"gte": ["amount_fen", 0]}}
                    ]
                },
            },
        )
    ).json()
    asset_category = (
        await admin_client.post(
            "/api/v1/admin/categories",
            json={
                "name": f"t-固定资产-{suffix}",
                "code": f"t-CAT-{suffix}-B",
                "form_schema": {
                    "type": "object",
                    "properties": {"asset_tag": {"type": "string"}},
                    "required": ["asset_tag"],
                },
                "approval_policy": {
                    "steps": [
                        {"order": 10, "role": "DEPT_MANAGER", "when": {"gte": ["amount_fen", 0]}}
                    ]
                },
            },
        )
    ).json()
    client, actor_id = await _client_for(user_factory, str(department_id))
    category_ids = [
        uuid.UUID(purpose_category["id"]),
        uuid.UUID(asset_category["id"]),
    ]
    try:
        yield {
            "client": client,
            "admin": admin_client,
            "user_factory": user_factory,
            "actor_id": actor_id,
            "department_id": str(department_id),
            "purpose_category": purpose_category,
            "asset_category": asset_category,
        }
    finally:
        await client.aclose()
        await _cleanup_actor_data(actor_id, category_ids)
        get_settings.cache_clear()


async def test_explicit_create_intent_asks_category_not_policy(draft_world) -> None:
    result = await _ask(draft_world["client"], "帮我创建采购申请")
    assert "请选择采购品类" in result["answer"]
    assert draft_world["purpose_category"]["name"] in result["answer"]
    assert draft_world["asset_category"]["name"] in result["answer"]
    assert "制度中没有找到" not in result["answer"]
    assert result["confirmation"] is None

    async with SessionFactory() as session:
        drafts = await session.scalar(
            select(PurchaseRequestRecord.id).where(
                PurchaseRequestRecord.requester_id == draft_world["actor_id"]
            )
        )
    assert drafts is None


async def test_unknown_category_reasks_and_cancel_clears_guidance(draft_world) -> None:
    first = await _ask(draft_world["client"], "帮我创建采购申请")
    invalid = await _ask(
        draft_world["client"], "不存在的品类", session_id=first["session_id"]
    )
    assert "请选择采购品类" in invalid["answer"]
    assert "没有找到" in invalid["answer"]

    cancelled = await _ask(
        draft_world["client"], "取消", session_id=first["session_id"]
    )
    assert "已取消" in cancelled["answer"]
    assert cancelled["confirmation"] is None


async def test_different_categories_ask_their_own_dynamic_fields(draft_world) -> None:
    purpose_first = await _ask(draft_world["client"], "帮我创建采购申请")
    purpose = await _ask(
        draft_world["client"],
        draft_world["purpose_category"]["name"],
        session_id=purpose_first["session_id"],
    )
    assert "申请标题" in purpose["answer"]

    asset_first = await _ask(draft_world["client"], "帮我创建采购申请")
    asset = await _ask(
        draft_world["client"],
        draft_world["asset_category"]["name"],
        session_id=asset_first["session_id"],
    )
    assert "申请标题" in asset["answer"]
    asset_tag = await _ask(
        draft_world["client"], "固定资产标签", session_id=asset["session_id"]
    )
    assert "asset_tag" in asset_tag["answer"]


async def test_invalid_price_reasks_without_writing(draft_world) -> None:
    first = await _ask(draft_world["client"], "帮我创建采购申请")
    sid = first["session_id"]
    answers = {
        "category": draft_world["purpose_category"]["name"],
        "title": "采购十台测试电脑",
        "purpose": "新员工办公",
        "item_name": "测试电脑",
        "quantity": "10",
        "unit": "台",
    }
    for value in answers.values():
        response = await _ask(draft_world["client"], value, session_id=sid)
        sid = response["session_id"]
    assert "单价" in response["answer"]

    invalid = await _ask(draft_world["client"], "-1", session_id=sid)
    assert "单价" in invalid["answer"]
    assert "必须是大于 0" in invalid["answer"]

    async with SessionFactory() as session:
        drafts = await session.scalar(
            select(PurchaseRequestRecord.id).where(
                PurchaseRequestRecord.requester_id == draft_world["actor_id"]
            )
        )
    assert drafts is None


async def test_full_guidance_confirms_once_with_owner_idempotency(draft_world) -> None:
    first = await _ask(draft_world["client"], "帮我创建采购申请")
    values = [
        draft_world["purpose_category"]["name"],
        "采购十台测试电脑",
        "新员工办公",
        "测试电脑",
        "10",
        "台",
        "6000",
        "2027-01-05",
        "新员工办公",
    ]
    result = first
    for value in values:
        result = await _ask(draft_world["client"], value, session_id=result["session_id"])

    confirmation = result["confirmation"]
    assert confirmation is not None
    assert confirmation["draft"]["category_id"] == draft_world["purpose_category"]["id"]
    assert confirmation["draft"]["items"][0]["quantity"] == 10
    assert confirmation["draft"]["items"][0]["unit_price_fen"] == 600_000
    assert confirmation["draft"]["form_data"] == {"purpose": "新员工办公"}

    payload = {
        "confirmation_token": confirmation["confirmation_token"],
        "proposal_id": confirmation["proposal_id"],
        "draft": confirmation["draft"],
    }
    first_create = await draft_world["client"].post(
        "/api/v1/chat/confirm-draft", json=payload
    )
    assert first_create.status_code == 200, first_create.text
    assert first_create.json()["replayed"] is False
    replay = await draft_world["client"].post(
        "/api/v1/chat/confirm-draft", json=payload
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["request_id"] == first_create.json()["request_id"]
    assert replay.json()["replayed"] is True

    other, _other_id = await _client_for(
        draft_world["user_factory"], draft_world["department_id"]
    )
    try:
        forbidden = await other.post("/api/v1/chat/confirm-draft", json=payload)
        assert forbidden.status_code == 404
    finally:
        await other.aclose()
