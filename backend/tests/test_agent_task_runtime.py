"""持久 Agent 任务队列的验收（plan3 阶段 3）。"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select

from app.application.coordinators.agent_tasks import (
    AgentTaskRunner,
    AgentTasksCoordinator,
    AgentTaskSnapshot,
)
from app.application.idempotency import IdempotencyCoordinator
from app.database import SessionFactory
from app.domain.agent_task import LEASE_SECONDS
from app.infrastructure.records.agent_run import AgentRunRecord
from app.infrastructure.records.agent_task import AgentTaskEventRecord, AgentTaskRecord
from app.infrastructure.records.auth import UserRecord
from app.infrastructure.records.knowledge import (
    ChatMessageRecord,
    ChatSessionRecord,
)
from app.infrastructure.repositories.agent_task_repo import AgentTaskRepository
from app.infrastructure.repositories.knowledge_repo import KnowledgeRepository
from scripts.agent_task_worker import answer

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
async def clean_tasks(user_factory) -> AsyncIterator[None]:
    created: list[uuid.UUID] = []
    async with SessionFactory() as session:
        await session.execute(
            delete(AgentTaskEventRecord).where(
                AgentTaskEventRecord.task_id.in_(
                    select(AgentTaskRecord.id)
                    .join(UserRecord, UserRecord.id == AgentTaskRecord.actor_id)
                    .where(UserRecord.username.like("t-%"))
                )
            )
        )
        await session.execute(
            delete(AgentTaskRecord).where(
                AgentTaskRecord.actor_id.in_(
                    select(UserRecord.id).where(UserRecord.username.like("t-%"))
                )
            )
        )
        await session.commit()
    yield created
    async with SessionFactory() as session:
        await session.execute(
            delete(AgentTaskEventRecord).where(
                AgentTaskEventRecord.task_id.in_(
                    select(AgentTaskRecord.id)
                    .join(UserRecord, UserRecord.id == AgentTaskRecord.actor_id)
                    .where(UserRecord.username.like("t-%"))
                )
            )
        )
        await session.execute(
            delete(AgentTaskRecord).where(
                AgentTaskRecord.actor_id.in_(
                    select(UserRecord.id).where(UserRecord.username.like("t-%"))
                )
            )
        )
        await session.commit()


@pytest.fixture
async def created(clean_tasks: None) -> list[uuid.UUID]:
    return clean_tasks


def _track(created: list[uuid.UUID], user_id: uuid.UUID) -> uuid.UUID:
    created.append(user_id)
    return user_id


@pytest.mark.unit
async def test_concurrent_claims_are_disjoint(
    created: list[uuid.UUID], user_factory
) -> None:
    account = await user_factory(roles=["REQUESTER"])
    actor_id = _track(created, account.id)
    async with SessionFactory() as session:
        repo = AgentTaskRepository(session)
        first = await repo.create(
            actor_id=actor_id, title="A", question="第一批数据是什么"
        )
        second = await repo.create(
            actor_id=actor_id, title="B", question="第二批数据是什么"
        )
        await session.commit()

    async def claim() -> uuid.UUID | None:
        async with SessionFactory() as session:
            record = await AgentTaskRepository(session).claim_next(
                worker_id=f"worker-{uuid.uuid4().hex[:6]}"
            )
            await session.commit()
            return record.id if record else None

    claimed = await asyncio.gather(claim(), claim())
    assert sorted(claimed) == sorted([first.id, second.id])


@pytest.mark.unit
async def test_stale_running_is_explicitly_recovered_once(
    created: list[uuid.UUID], user_factory
) -> None:
    account = await user_factory(roles=["REQUESTER"])
    actor_id = _track(created, account.id)
    async with SessionFactory() as session:
        repo = AgentTaskRepository(session)
        record = await repo.create(
            actor_id=actor_id, title="崩溃恢复", question="只读分析"
        )
        await session.commit()
        task_id = record.id

    async with SessionFactory() as session:
        first = await AgentTaskRepository(session).claim_next(worker_id="crashed")
        assert first is not None
        first.lease_until = first.lease_until.replace(year=2020)
        await session.commit()

    async with SessionFactory() as session:
        second = await AgentTaskRepository(session).claim_next(worker_id="new")
        assert second is not None
        assert second.id == task_id
        assert second.attempts == 2
        events = await AgentTaskRepository(session).events(task_id=task_id)
    assert [event.event_type for event in reversed(events)] == [
        "TASK_CREATED",
        "TASK_CLAIMED",
        "TASK_RECOVERED",
    ]


@pytest.mark.unit
async def test_runner_finishes_and_ignores_old_version_fence(
    created: list[uuid.UUID],
    user_factory,
) -> None:
    account = await user_factory(roles=["REQUESTER"])
    actor_id = _track(created, account.id)
    async with SessionFactory() as session:
        record = await AgentTaskRepository(session).create(
            actor_id=actor_id, title="成功任务", question="列出我的申请"
        )
        await session.commit()
        task_id = record.id

    async def handler(snapshot) -> dict[str, object]:
        assert snapshot.attempt == 1
        return {"answer": "完成", "tools": 1}

    runner = AgentTaskRunner(
        session_factory=SessionFactory,
        handler=handler,
        worker_id="success-worker",
        heartbeat_seconds=LEASE_SECONDS,
    )
    assert await runner.run_once() is True

    async with SessionFactory() as session:
        stored = await session.get(AgentTaskRecord, task_id)
    assert stored is not None and stored.status == "SUCCEEDED"
    assert stored.result == {"answer": "完成", "tools": 1}

    async with SessionFactory() as session:
        repo = AgentTaskRepository(session)
        saved = await repo.finish(
            task_id=task_id,
            expected_version=1,
            status="FAILED",
            failure_reason="旧 Worker",
        )
    assert saved is False


@pytest.mark.unit
async def test_runner_reports_failure_without_requeue(
    created: list[uuid.UUID], user_factory
) -> None:
    account = await user_factory(roles=["REQUESTER"])
    actor_id = _track(created, account.id)
    async with SessionFactory() as session:
        record = await AgentTaskRepository(session).create(
            actor_id=actor_id, title="失败任务", question="只读"
        )
        await session.commit()
        task_id = record.id

    async def handler(snapshot) -> dict[str, object]:
        raise RuntimeError("模型不可用")

    runner = AgentTaskRunner(
        session_factory=SessionFactory,
        handler=handler,
        worker_id="failure-worker",
        heartbeat_seconds=LEASE_SECONDS,
    )
    assert await runner.run_once() is True
    async with SessionFactory() as session:
        stored = await session.get(AgentTaskRecord, task_id)
    assert stored is not None and stored.status == "FAILED"
    # 2C.5 / #34：落库的是**固定话术**，异常原文（可能带内部地址）只进日志
    assert "任务执行失败" in str(stored.failure_reason)
    assert "模型不可用" not in str(stored.failure_reason)


@pytest.mark.unit
async def test_heartbeat_failure_does_not_sink_a_successful_task(
    created: list[uuid.UUID],
    user_factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """心跳抛异常不得让 run_once 报错、更不得把成功任务标失败（审查 1.6）。

    修复前：heartbeat 任务的异常会从收尾的 `await beat` 再抛一遍，
    成功执行的结果被盖成异常向上传播 —— 上一层的 Worker 主循环又没有
    兜底，进程直接退出，巡检跟着消失。
    """
    account = await user_factory(roles=["REQUESTER"])
    actor_id = _track(created, account.id)
    async with SessionFactory() as session:
        record = await AgentTaskRepository(session).create(
            actor_id=actor_id, title="心跳抖动", question="只读"
        )
        await session.commit()
        task_id = record.id

    async def broken_heartbeat(
        self, *, task_id, expected_version, worker_id
    ):
        raise RuntimeError("数据库抖一下")

    monkeypatch.setattr(AgentTaskRepository, "heartbeat", broken_heartbeat)

    async def handler(snapshot) -> dict[str, object]:
        await asyncio.sleep(0.15)  # 跨过至少一次心跳周期
        return {"answer": "完成"}

    runner = AgentTaskRunner(
        session_factory=SessionFactory,
        handler=handler,
        worker_id="beat-worker",
        heartbeat_seconds=0.05,
    )
    assert await runner.run_once() is True

    async with SessionFactory() as session:
        stored = await session.get(AgentTaskRecord, task_id)
    assert stored is not None and stored.status == "SUCCEEDED"
    assert stored.result == {"answer": "完成"}


@pytest.mark.unit
async def test_worker_main_loop_survives_run_once_exceptions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run_once 抛异常：Worker 主循环退避重试不退出，巡检照跑（审查 1.6）。"""
    import scripts.agent_task_worker as worker

    monkeypatch.setattr(worker, "_IDLE_SLEEP_SECONDS", 0.0)
    monkeypatch.setattr(worker, "_LOOP_ERROR_BACKOFF_SECONDS", 0.0)
    monkeypatch.setattr(worker, "PATROL_INTERVAL_SECONDS", 0.0)

    patrols = {"count": 0}

    async def fake_patrol() -> None:
        patrols["count"] += 1

    monkeypatch.setattr(worker, "_patrol", fake_patrol)

    class FlakyRunner:
        def __init__(self) -> None:
            self.calls = 0

        async def run_once(self) -> bool:
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("第一轮炸了")
            return False

    flaky = FlakyRunner()
    task = asyncio.create_task(worker.main(runner=flaky))
    try:
        for _ in range(1000):
            await asyncio.sleep(0)
            if flaky.calls >= 3 and patrols["count"] >= 2:
                break
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    assert flaky.calls >= 3, "异常后主循环必须继续取任务"
    assert patrols["count"] >= 2, "巡检不能因为执行异常而停"


@pytest.mark.unit
async def test_waiting_input_releases_then_resume_requeues(
    created: list[uuid.UUID],
    user_factory,
) -> None:
    account = await user_factory(roles=["REQUESTER"])
    actor_id = _track(created, account.id)
    async with SessionFactory() as session:
        repo = AgentTaskRepository(session)
        await repo.create(
            actor_id=actor_id, title="等待输入", question="需要更多信息"
        )
        await session.commit()
        claimed = await repo.claim_next(worker_id="waiting-worker")
        assert claimed is not None
        task_id = claimed.id
        await session.commit()

    async with SessionFactory() as session:
        repo = AgentTaskRepository(session)
        assert await repo.release_for_input(
            task_id=task_id,
            expected_version=claimed.version,
            worker_id="waiting-worker",
        )
        await session.commit()

    async with SessionFactory() as session:
        stored = await session.get(AgentTaskRecord, task_id)
    assert stored is not None and stored.status == "WAITING_INPUT"
    assert stored.claimed_by is None

    async with SessionFactory() as session:
        repo = AgentTaskRepository(session)
        assert await repo.resume_waiting(
            task_id=task_id,
            actor_id=actor_id,
            expected_version=stored.version,
        )
        await session.commit()
        again = await repo.claim_next(worker_id="resume-worker")
    assert again is not None and again.status == "RUNNING"


@pytest.mark.unit
async def test_api_start_is_idempotent_and_enforces_two_active(
    client: AsyncClient, created: list[uuid.UUID], user_factory
) -> None:
    account = await user_factory(roles=["REQUESTER"])
    _track(created, account.id)
    transport = AsyncClient(transport=client._transport, base_url="http://test")
    from tests.conftest import login_as

    await login_as(transport, account)
    key = uuid.uuid4().hex
    body = {"title": "API 任务", "question": "我的最近申请有哪些"}
    first = await transport.post(
        "/api/v1/agent-tasks", json=body, headers={"Idempotency-Key": key}
    )
    second = await transport.post(
        "/api/v1/agent-tasks", json=body, headers={"Idempotency-Key": key}
    )
    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text
    assert first.json()["id"] == second.json()["id"]

    listed = await transport.get("/api/v1/agent-tasks")
    assert listed.status_code == 200, listed.text
    assert listed.json()["total"] == 1, listed.text

    third_key = uuid.uuid4().hex
    third = await transport.post(
        "/api/v1/agent-tasks",
        json={"title": "超限", "question": "还有什么申请"},
        headers={"Idempotency-Key": third_key},
    )
    assert third.status_code == 201, third.text

    fourth = await transport.post(
        "/api/v1/agent-tasks",
        json={"title": "超限", "question": "还有什么申请"},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert fourth.status_code == 409, fourth.text
    await transport.aclose()


async def test_actor_quota_guard_serializes_count_with_insert(
    created: list[uuid.UUID],
    user_factory,
) -> None:
    """数据库锁必须跨过“读名额 + 写任务”的整个事务，不能先查再插。"""

    account = await user_factory(roles=["REQUESTER"])
    actor_id = _track(created, account.id)
    async with SessionFactory() as seeded:
        await AgentTaskRepository(seeded).create(
            actor_id=actor_id,
            title="已有任务",
            question="只读任务",
        )
        await seeded.commit()

    async with SessionFactory() as first:
        first_repo = AgentTaskRepository(first)
        await first_repo.acquire_actor_quota_lock(actor_id=actor_id)
        await first_repo.create(
            actor_id=actor_id,
            title="并发任务",
            question="只读任务",
        )

        async def try_guard() -> int:
            async with SessionFactory() as second:
                second_repo = AgentTaskRepository(second)
                await second_repo.acquire_actor_quota_lock(actor_id=actor_id)
                return await second_repo.active_count(actor_id=actor_id)

        guarded = asyncio.create_task(try_guard())
        await asyncio.sleep(0.05)
        assert not guarded.done()
        await first.commit()
        assert await asyncio.wait_for(guarded, timeout=2) == 2


class SimulatedProcessAbort(BaseException):
    pass


@pytest.mark.unit
@pytest.mark.parametrize(
    "checkpoint",
    ["after_model", "after_tool", "after_checkpoint_commit", "before_notification"],
)
async def test_process_abort_at_checkpoint_recovers_without_duplicate_side_effect(
    checkpoint: str,
    created: list[uuid.UUID],
    user_factory,
) -> None:
    account = await user_factory(roles=["REQUESTER"])
    actor_id = _track(created, account.id)
    async with SessionFactory() as session:
        record = await AgentTaskRepository(session).create(
            actor_id=actor_id,
            title=f"崩溃检查点-{checkpoint}",
            question="只读分析",
        )
        await session.commit()
        task_id = record.id

    writes: list[str] = []

    async def crashing_handler(snapshot: AgentTaskSnapshot) -> dict[str, object]:
        writes.append(checkpoint)
        raise SimulatedProcessAbort()

    crashed = AgentTaskRunner(
        session_factory=SessionFactory,
        handler=crashing_handler,
        worker_id=f"crashed-{checkpoint}",
        heartbeat_seconds=LEASE_SECONDS,
    )
    with pytest.raises(SimulatedProcessAbort):
        await crashed.run_once()

    async with SessionFactory() as session:
        stored = await session.get(AgentTaskRecord, task_id)
        assert stored is not None and stored.status == "RUNNING"
        stored.lease_until = stored.lease_until.replace(year=2020)
        await session.commit()

    async def recovery_handler(snapshot: AgentTaskSnapshot) -> dict[str, object]:
        return {"answer": "recovered", "reused_checkpoint": True}

    recovered = AgentTaskRunner(
        session_factory=SessionFactory,
        handler=recovery_handler,
        worker_id=f"recovered-{checkpoint}",
        heartbeat_seconds=LEASE_SECONDS,
    )
    assert await recovered.run_once() is True

    async with SessionFactory() as session:
        stored = await session.get(AgentTaskRecord, task_id)
        events = await AgentTaskRepository(session).events(task_id=task_id)
    assert stored is not None and stored.status == "SUCCEEDED"
    assert stored.attempts == 2
    assert stored.result == {"answer": "recovered", "reused_checkpoint": True}
    assert writes == [checkpoint]
    assert any(event.event_type == "TASK_RECOVERED" for event in events)


@pytest.mark.unit
async def test_finished_agent_result_is_delivered_without_reexecution(
    created: list[uuid.UUID], user_factory
) -> None:
    account = await user_factory(roles=["REQUESTER"])
    actor_id = _track(created, account.id)
    async with SessionFactory() as session:
        chat_session = ChatSessionRecord(user_id=actor_id, title="通知前崩溃")
        session.add(chat_session)
        await session.flush()
        run = AgentRunRecord(
            session_id=chat_session.id,
            actor_id=actor_id,
            question="只读分析",
            status="FINISHED",
            answer="已完成且已持久化",
            trace=[{"kind": "tool_call", "tool": "list_my_purchase_requests"}],
        )
        session.add(run)
        await session.commit()

    result = await answer(
        AgentTaskSnapshot(
            id=uuid.uuid4(),
            actor_id=actor_id,
            title="通知前崩溃",
            question="只读分析",
            attempt=2,
            version=2,
            worker_id="recovery-worker",
        )
    )

    assert result["answer"] == "已完成且已持久化"
    assert result["agent_run_id"] == str(run.id)
    assert result["agent_reused_steps"] == 1
    assert result["recovered_without_reexecution"] is True
    async with SessionFactory() as session:
        await session.execute(delete(AgentRunRecord).where(AgentRunRecord.id == run.id))
        await session.execute(
            delete(ChatSessionRecord).where(ChatSessionRecord.id == chat_session.id)
        )
        await session.commit()


@pytest.mark.unit
async def test_notifications_merge_by_task_and_watermark(
    created: list[uuid.UUID], user_factory
) -> None:
    account = await user_factory(roles=["REQUESTER"])
    actor_id = _track(created, account.id)
    async with SessionFactory() as session:
        repo = AgentTaskRepository(session)
        first = await repo.create(actor_id=actor_id, title="A", question="只读 A")
        second = await repo.create(actor_id=actor_id, title="B", question="只读 B")
        await session.commit()
        first_id, second_id = first.id, second.id

    for task_id, status in ((first_id, "SUCCEEDED"), (second_id, "FAILED")):
        async with SessionFactory() as session:
            repo = AgentTaskRepository(session)
            claimed = await repo.claim_next(worker_id=f"notification-{task_id}")
            assert claimed is not None
            await repo.finish(
                task_id=claimed.id,
                expected_version=claimed.version,
                status=status,
                result={"answer": "done"} if status == "SUCCEEDED" else None,
                failure_reason=None if status == "SUCCEEDED" else "failed",
                worker_id=f"notification-{task_id}",
            )
            await session.commit()

    async with SessionFactory() as session:
        repo = AgentTaskRepository(session)
        coordinator = AgentTasksCoordinator(
            tasks=repo,
            idempotency=IdempotencyCoordinator(
                claim_session_factory=SessionFactory,
                session=session,
            ),
            uow=session,
        )
        page = await coordinator.list_notifications(actor_id=actor_id, after_seq=0)
        assert len(page["items"]) == 2
        assert {item["task_id"] for item in page["items"]} == {str(first_id), str(second_id)}
        next_seq = page["next_seq"]
        assert next_seq > 0
        replay = await coordinator.list_notifications(
            actor_id=actor_id,
            after_seq=next_seq,
        )
        assert replay["items"] == []
        assert replay["next_seq"] == next_seq


async def test_recent_message_query_pushes_limit_into_database(
    created: list[uuid.UUID],
    user_factory,
) -> None:
    account = await user_factory(roles=["REQUESTER"])
    actor_id = _track(created, account.id)
    async with SessionFactory() as session:
        chat = ChatSessionRecord(user_id=actor_id, title="长会话")
        session.add(chat)
        await session.flush()
        chat_id = chat.id
        for seq in range(1, 9):
            session.add(
                ChatMessageRecord(
                    session_id=chat_id,
                    role="USER" if seq % 2 else "ASSISTANT",
                    content=f"message-{seq}",
                    seq=seq,
                )
            )
        await session.commit()

    try:
        async with SessionFactory() as session:
            rows = await KnowledgeRepository(session).recent_messages(
                session_id=chat_id,
                limit=4,
            )
        assert [row.seq for row in rows] == [5, 6, 7, 8]
    finally:
        async with SessionFactory() as session:
            stored = await session.get(ChatSessionRecord, chat_id)
            if stored is not None:
                await session.delete(stored)
                await session.commit()
