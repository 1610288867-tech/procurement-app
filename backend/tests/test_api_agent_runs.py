"""管理端 Agent 运行轨迹（阶段 4.1）。

测的是"**能看见**"这条链：列表 → 详情 → 轨迹顺序 → 权限。
轨迹本身怎么产生（Agent 循环每步 `save_trace`）由 M12++ 的用例覆盖，
这里直接落库造行 —— 不为了测一个只读接口去调真模型（慢、还可能 429）。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Callable

import pytest
from httpx import AsyncClient
from sqlalchemy import delete

from app.database import SessionFactory
from app.domain.agent_run import RUN_FINISHED, RUN_INTERRUPTED
from app.infrastructure.records.agent_run import AgentRunRecord
from app.infrastructure.records.knowledge import ChatSessionRecord
from app.infrastructure.repositories.agent_run_repo import AgentRunRepository
from tests.conftest import Account, UserFactory, login_as

pytestmark = pytest.mark.integration

MakeRun = Callable[..., object]


def _trace() -> list[dict[str, object]]:
    return [
        {
            "round": 1,
            "kind": "tool_call",
            "detail": "调 search_policy",
            "call_id": "call-1",
            "tool": "search_policy",
            "arguments": '{"question": "公开招标"}',
            "duration_ms": 3.5,
            "model_tool_call_deltas": [
                {
                    "index": 0,
                    "id": "call-1",
                    "type": "function",
                    "function": {
                        "name": "search_policy",
                        "arguments": '{"question":',
                    },
                },
                {
                    "index": 0,
                    "function": {"arguments": ' "公开招标"}'},
                },
            ],
        },
        {
            "round": 1,
            "kind": "tool_result",
            "detail": "命中的制度片段原文",
            "call_id": "call-1",
            "tool": "search_policy",
            "arguments": None,
            "duration_ms": 41.2,
        },
        {
            "round": 2,
            "kind": "answer",
            "detail": "最终回答",
            "call_id": None,
            "tool": None,
            "arguments": None,
            "duration_ms": 812.0,
            "total_tokens": 355,
        },
    ]


@pytest.fixture
async def make_run(user_factory: UserFactory) -> AsyncIterator[MakeRun]:
    """造一次运行（含它所属的会话），用例结束后按 id 删干净。

    清理顺序有讲究：`agent_runs` → `chat_sessions` → （`user_factory` 自己删账号）。
    `chat_sessions.user_id` 是 RESTRICT，漏删会话会让 teardown 在**删账号**那一步
    撞外键，而报错出现在别的 fixture 里 —— 实测过这种"看不出是谁没清"的现场。
    """
    run_ids: list[uuid.UUID] = []
    session_ids: list[uuid.UUID] = []

    async def make(
        *,
        actor: Account,
        status: str = RUN_FINISHED,
        trace: list[dict[str, object]] | None = None,
        question: str = "我提交过哪些采购申请？",
        answer: str | None = "你最近提交了 3 张申请。",
        stop_reason: str | None = None,
    ) -> uuid.UUID:
        async with SessionFactory() as session:
            chat = ChatSessionRecord(user_id=actor.id, title=question[:200])
            session.add(chat)
            await session.flush()
            record = AgentRunRecord(
                session_id=chat.id,
                actor_id=actor.id,
                question=question,
                status=status,
                trace=_trace() if trace is None else trace,
                stop_reason=stop_reason,
                answer=answer,
            )
            session.add(record)
            await session.commit()
            run_ids.append(record.id)
            session_ids.append(chat.id)
            return record.id

    try:
        yield make
    finally:
        async with SessionFactory() as session:
            if run_ids:
                await session.execute(
                    delete(AgentRunRecord).where(AgentRunRecord.id.in_(run_ids))
                )
            if session_ids:
                await session.execute(
                    delete(ChatSessionRecord).where(ChatSessionRecord.id.in_(session_ids))
                )
            await session.commit()


async def test_list_and_detail_expose_the_trace(
    admin_client: AsyncClient, user_factory: UserFactory, make_run: MakeRun
) -> None:
    actor = await user_factory(roles=["REQUESTER"])
    run_id = await make_run(actor=actor)

    listed = await admin_client.get("/api/v1/admin/agent-runs", params={"limit": 100})
    assert listed.status_code == 200
    body = listed.json()
    row = next(item for item in body["items"] if item["id"] == str(run_id))
    assert row["status"] == RUN_FINISHED
    assert row["answer"].startswith("你最近提交了")
    assert row["steps"] == 3
    assert row["actor_id"] == str(actor.id)
    # 列表与总条数必须自洽：翻页界面靠 total 算页数，两者对不上就会"最后一页是空的"
    assert body["total"] >= len(body["items"])

    detail = await admin_client.get(f"/api/v1/admin/agent-runs/{run_id}")
    assert detail.status_code == 200
    payload = detail.json()
    assert payload["question"] == "我提交过哪些采购申请？"
    steps = payload["steps_detail"]
    assert [step["round"] for step in steps] == [1, 1, 2]
    assert [step["kind"] for step in steps] == ["tool_call", "tool_result", "answer"]
    assert steps[0]["call_id"] == "call-1"
    assert steps[0]["tool"] == "search_policy"
    assert steps[0]["model_tool_call_deltas"] == [
        {
            "index": 0,
            "id": "call-1",
            "type": "function",
            "function": {
                "name": "search_policy",
                "arguments": '{"question":',
            },
        },
        {
            "index": 0,
            "function": {"arguments": ' "公开招标"}'},
        },
    ]
    assert steps[0]["duration_ms"] == pytest.approx(3.5)
    assert steps[2]["total_tokens"] == 355
    # 工具步没有 token：给 None 而不是 0 —— 0 会被读成"这次没花 token"
    assert steps[0]["total_tokens"] is None


async def test_two_sessions_cannot_resume_the_same_run(
    user_factory: UserFactory, make_run: MakeRun
) -> None:
    actor = await user_factory(roles=["REQUESTER"])
    run_id = await make_run(
        actor=actor, status=RUN_INTERRUPTED, stop_reason="连接断开", answer=None
    )

    async def claim() -> int | None:
        async with SessionFactory() as session:
            claimed = await AgentRunRepository(session).mark_running(run_id=run_id)
            await session.commit()
            return claimed

    first, second = await asyncio.gather(claim(), claim())
    assert sum(value is not None for value in (first, second)) == 1
    assert all(value is None or value >= 2 for value in (first, second))


async def test_old_worker_cannot_write_after_a_new_resume(
    user_factory: UserFactory, make_run: MakeRun
) -> None:
    actor = await user_factory(roles=["REQUESTER"])
    run_id = await make_run(
        actor=actor, status=RUN_INTERRUPTED, stop_reason="连接断开", answer=None
    )
    repo = AgentRunRepository

    async with SessionFactory() as session:
        old_version = await repo(session).mark_running(run_id=run_id)
        await session.commit()
    assert old_version is not None

    async with SessionFactory() as session:
        assert await repo(session).mark_interrupted(
            run_id=run_id, reason="旧 Worker 再次断开", expected_version=old_version
        )
        await session.commit()

    async with SessionFactory() as session:
        new_version = await repo(session).mark_running(run_id=run_id)
        await session.commit()
    assert new_version is not None and new_version > old_version

    async with SessionFactory() as session:
        wrote_old = await repo(session).save_trace(
            run_id=run_id,
            trace=[{"kind": "answer", "detail": "旧回答"}],
            expected_version=old_version,
        )
        await session.commit()
    assert wrote_old is False

    async with SessionFactory() as session:
        wrote_new = await repo(session).save_trace(
            run_id=run_id,
            trace=[{"kind": "answer", "detail": "新回答"}],
            expected_version=new_version,
        )
        await session.commit()
    assert wrote_new is True

    async with SessionFactory() as session:
        old_finish = await repo(session).finish(
            run_id=run_id,
            status=RUN_FINISHED,
            answer="旧 Worker 的迟到回答",
            stop_reason="answered",
            expected_version=old_version,
        )
        await session.commit()
    assert old_finish is False

    async with SessionFactory() as session:
        new_finish = await repo(session).finish(
            run_id=run_id,
            status=RUN_FINISHED,
            answer="新 Worker 的回答",
            stop_reason="answered",
            expected_version=new_version,
        )
        await session.commit()
    assert new_finish is True
    async with SessionFactory() as session:
        row = await session.get(AgentRunRecord, run_id)
    assert row is not None and row.answer == "新 Worker 的回答"


async def test_unknown_run_is_404(admin_client: AsyncClient) -> None:
    response = await admin_client.get(f"/api/v1/admin/agent-runs/{uuid.uuid4()}")
    assert response.status_code == 404


async def test_status_filter_and_invalid_status(
    admin_client: AsyncClient, user_factory: UserFactory, make_run: MakeRun
) -> None:
    actor = await user_factory(roles=["REQUESTER"])
    finished = await make_run(actor=actor, status=RUN_FINISHED)
    interrupted = await make_run(
        actor=actor, status=RUN_INTERRUPTED, stop_reason="连接断开", answer=None
    )

    filtered = await admin_client.get(
        "/api/v1/admin/agent-runs", params={"status": RUN_INTERRUPTED, "limit": 100}
    )
    assert filtered.status_code == 200
    rows = filtered.json()["items"]
    assert all(item["status"] == RUN_INTERRUPTED for item in rows)
    ids = {item["id"] for item in rows}
    assert str(interrupted) in ids
    assert str(finished) not in ids

    bad = await admin_client.get(
        "/api/v1/admin/agent-runs", params={"status": "NOT_A_STATUS"}
    )
    # 形状层（Literal）先拦：422 且不该走到协调者
    assert bad.status_code == 422


async def test_non_admin_only_sees_own_runs(
    client: AsyncClient, user_factory: UserFactory, make_run: MakeRun
) -> None:
    """非管理员：列表里只有自己的；别人的运行**详情**给 404（不是 403）。"""
    admin = await user_factory(roles=["ADMIN"])
    admin_run = await make_run(actor=admin)
    requester = await user_factory(roles=["REQUESTER"])
    own_run = await make_run(actor=requester, question="我自己提过哪些申请？")
    await login_as(client, requester)

    listed = await client.get("/api/v1/admin/agent-runs", params={"limit": 100})
    assert listed.status_code == 200
    ids = {row["id"] for row in listed.json()["items"]}
    assert str(own_run) in ids
    assert str(admin_run) not in ids
    # 可见范围进 WHERE：total 也必须是"自己的"那部分，否则翻页会翻出空页
    assert listed.json()["total"] == len(ids)

    own = await client.get(f"/api/v1/admin/agent-runs/{own_run}")
    assert own.status_code == 200

    other = await client.get(f"/api/v1/admin/agent-runs/{admin_run}")
    assert other.status_code == 404


async def test_admin_can_filter_by_actor(
    admin_client: AsyncClient, user_factory: UserFactory, make_run: MakeRun
) -> None:
    first = await user_factory(roles=["REQUESTER"])
    second = await user_factory(roles=["REQUESTER"])
    mine = await make_run(actor=first)
    other = await make_run(actor=second)

    filtered = await admin_client.get(
        "/api/v1/admin/agent-runs", params={"actor": str(first.id), "limit": 100}
    )
    assert filtered.status_code == 200
    ids = {row["id"] for row in filtered.json()["items"]}
    assert str(mine) in ids
    assert str(other) not in ids


async def test_non_admin_cannot_widen_scope_with_actor_param(
    client: AsyncClient, user_factory: UserFactory, make_run: MakeRun
) -> None:
    """`actor` 参数是**筛选**，不是**提权**：非管理员传别人的 id 也只能看到自己的。"""
    admin = await user_factory(roles=["ADMIN"])
    await make_run(actor=admin)
    requester = await user_factory(roles=["REQUESTER"])
    await make_run(actor=requester)
    await login_as(client, requester)

    widened = await client.get(
        "/api/v1/admin/agent-runs", params={"actor": str(admin.id), "limit": 100}
    )
    assert widened.status_code == 200
    rows = widened.json()["items"]
    # 一个都不该是别人的：可见范围优先于筛选条件
    assert all(row["actor_id"] == str(requester.id) for row in rows)
