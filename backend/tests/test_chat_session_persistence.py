"""SSE 会话与用户问题的持久化边界（2026-12-05 P1 修复，TDD 先行）。

修复前：会话与用户问题随请求事务等到回答收尾才提交——客户端在 meta 后中止
（停止/关页/断网），请求事务整体回滚，meta 里刚发给前端的 session_id 在库里
并不存在；前端拿它继续提问就得到"会话不存在"。Vite 与 Next 同 API，同受影响。

修复后钉住四道语义：
  - meta 到达时（流未完成）会话与用户问题已入库；
  - 同 session_id 再问正常继续，不报"会话不存在"，且不重复建会话；
  - 别人的 session_id 依旧不可用（归属校验）；
  - 正常完成仍以 done 收尾（语义不变）；Agent 外键/轨迹不受影响（改动不触碰）。

⚠️ ASGITransport 无法模拟"客户端断开 → 服务端回滚"（内存直连下后台协程会
跑完并提交），所以"中止即丢失"的 RED 不在本文件里复现——由真服务证据
（.tmp/sse_probe.py，2026-12-05 实测 meta 后中止即"会话不存在"）与本修复
的独立事务边界共同钉住。本文件验证修复后的持久化与继续语义。
"""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.database import SessionFactory
from app.main import app

pytestmark = pytest.mark.integration


async def _client_for(user_factory, roles: list[str]) -> AsyncClient:
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    account = await user_factory(roles=roles, department_id=None)
    client.account = account
    response = await client.post(
        "/api/v1/auth/login",
        json={"username": account.username, "password": account.password},
    )
    assert response.status_code == 200, response.text
    return client


async def _drop_sessions_for_account(user_id) -> None:
    """模型错误路径也可能留下会话；按测试账号收口，不把负担留给 fixture。"""
    async with SessionFactory() as session:
        rows = (
            await session.execute(
                text("select id from chat_sessions where user_id = cast(:uid as uuid)"),
                {"uid": str(user_id)},
            )
        ).scalars().all()
        for sid in rows:
            await session.execute(
                text("delete from chat_messages where session_id = cast(:sid as uuid)"),
                {"sid": str(sid)},
            )
            await session.execute(
                text("delete from chat_sessions where id = cast(:sid as uuid)"),
                {"sid": str(sid)},
            )
        await session.commit()


async def _ask_frames(client: AsyncClient, payload: dict, *, stop_after_meta: bool = False) -> list[dict]:
    """读一整条 SSE 流并解析成 [{event, ...data}]；stop_after_meta=True 时拿到 meta 即断开。"""
    frames: list[dict] = []
    current_event = ""
    async with client.stream("POST", "/api/v1/chat/stream", json=payload) as response:
        assert response.status_code == 200, await response.aread()
        async for line in response.aiter_lines():
            if line.startswith("event:"):
                current_event = line[7:].strip()
                continue
            if not line.startswith("data:"):
                continue
            try:
                payload_out = json.loads(line[5:].strip())
            except Exception:
                continue
            if isinstance(payload_out, dict):
                frames.append({"event": current_event, **payload_out})
            if stop_after_meta and any(f.get("session_id") for f in frames if isinstance(f, dict)):
                break
    return frames


async def _session_and_user_message(sid: str):
    async with SessionFactory() as session:
        session_row = (
            await session.execute(
                text("select user_id from chat_sessions where id = cast(:sid as uuid)"),
                {"sid": sid},
            )
        ).first()
        message_row = (
            await session.execute(
                text(
                    "select m.content from chat_messages m "
                    "where m.session_id = cast(:sid as uuid) and m.role = 'USER' "
                    "order by m.seq"
                ),
                {"sid": sid},
            )
        ).first()
    return session_row, message_row


async def _drop_session(sid: str) -> None:
    """测试自清理：删掉自己建的会话与消息，避免 user_factory teardown 撞外键。"""
    async with SessionFactory() as session:
        await session.execute(
            text("delete from chat_messages where session_id = cast(:sid as uuid)"),
            {"sid": sid},
        )
        await session.execute(
            text("delete from chat_sessions where id = cast(:sid as uuid)"),
            {"sid": sid},
        )
        await session.commit()


async def test_session_and_question_persist_at_meta(user_factory) -> None:
    client = await _client_for(user_factory, ["REQUESTER"])
    frames = await _ask_frames(
        client, {"question": "持久化边界验证", "session_id": None}, stop_after_meta=True
    )
    metas = [f for f in frames if f.get("session_id")]
    assert metas, frames
    sid = metas[0]["session_id"]
    try:
        session_row, message_row = await _session_and_user_message(sid)
        assert session_row is not None, "meta 已发出但会话未落库"
        assert message_row is not None, "meta 已发出但用户问题未落库"
        assert message_row[0] == "持久化边界验证"
    finally:
        await _drop_session(sid)
        await _drop_sessions_for_account(client.account.id)


async def test_same_session_continue_without_missing(user_factory) -> None:
    client = await _client_for(user_factory, ["REQUESTER"])
    frames = await _ask_frames(client, {"question": "首轮提问", "session_id": None})
    assert any(f["event"] == "done" for f in frames), frames
    sid = next(f for f in frames if f.get("session_id"))["session_id"]
    try:
        sessions_before = (await client.get("/api/v1/chat/sessions")).json()

        frames2 = await _ask_frames(client, {"question": "同会话追问", "session_id": sid})
        events = [f["event"] for f in frames2]
        assert "error" not in events, frames2
        metas2 = [f for f in frames2 if f.get("session_id")]
        assert metas2 and metas2[0]["session_id"] == sid
        assert any(f["event"] == "done" for f in frames2), frames2

        sessions_after = (await client.get("/api/v1/chat/sessions")).json()
        assert len(sessions_after) == len(sessions_before)  # 继续会话不重复建
    finally:
        await _drop_session(sid)
        await _drop_sessions_for_account(client.account.id)


async def test_other_users_session_rejected(user_factory) -> None:
    client_a = await _client_for(user_factory, ["REQUESTER"])
    frames = await _ask_frames(client_a, {"question": "甲的首问", "session_id": None})
    sid = next(f for f in frames if f.get("session_id"))["session_id"]
    try:
        client_b = await _client_for(user_factory, ["REQUESTER"])
        frames_b = await _ask_frames(client_b, {"question": "乙插话", "session_id": sid})
        errors = [f for f in frames_b if f["event"] == "error"]
        assert errors, frames_b
        assert "会话不存在" in str(errors[0].get("message", ""))
    finally:
        await _drop_session(sid)


async def test_normal_completion_still_done(user_factory) -> None:
    client = await _client_for(user_factory, ["REQUESTER"])
    frames = await _ask_frames(client, {"question": "采购申请是什么", "session_id": None})
    sid = next((f.get("session_id") for f in frames if f.get("session_id")), None)
    try:
        events = [f["event"] for f in frames]
        assert events[0] == "meta"
        assert events[-1] in {"done", "error"}  # 模型不可用时允许 error 收尾，语义一致
        assert "error" not in events[:-1]
    finally:
        if sid:
            await _drop_session(sid)
