"""运行中/排队中任务的取消边界。"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from sqlalchemy import delete, select

from app.application.coordinators.agent_tasks import AgentTaskRunner
from app.database import SessionFactory
from app.domain.agent_task import LEASE_SECONDS
from app.infrastructure.records.agent_task import AgentTaskEventRecord, AgentTaskRecord
from app.infrastructure.records.auth import UserRecord
from app.infrastructure.repositories.agent_task_repo import AgentTaskRepository

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
async def clean_agent_tasks() -> AsyncIterator[None]:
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
    yield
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


@pytest.mark.integration
async def test_running_task_finishes_cancelled_not_succeeded(user_factory) -> None:
    account = await user_factory(roles=["REQUESTER"])
    actor_id = account.id
    async with SessionFactory() as session:
        repo = AgentTaskRepository(session)
        record = await repo.create(actor_id=actor_id, title="取消", question="只读")
        await session.commit()
        task_id = record.id
        claimed = await repo.claim_next(worker_id="cancel-worker")
        assert claimed is not None
        await session.commit()

    async with SessionFactory() as session:
        repo = AgentTaskRepository(session)
        assert await repo.request_cancel(
            task_id=task_id,
            actor_id=actor_id,
            expected_version=claimed.version,
        )
        await session.commit()

    async def handler(snapshot) -> dict[str, object]:
        return {"answer": "完成"}

    runner = AgentTaskRunner(
        session_factory=SessionFactory,
        handler=handler,
        worker_id="cancel-worker",
        heartbeat_seconds=LEASE_SECONDS,
    )
    assert await runner.run_once() is True
    async with SessionFactory() as session:
        stored = await session.get(AgentTaskRecord, task_id)
    assert stored is not None and stored.status == "CANCELLED"
    assert stored.result is None


@pytest.mark.integration
async def test_cancel_requested_midrun_finishes_cancelled_not_succeeded(user_factory) -> None:
    """**handler 执行期间收到取消请求：终态 CANCELLED，不得覆盖成 SUCCEEDED。**

    既有用例钉住的是「run_once 开始前已取消」（走 run_once 开头的扫尾分支，
    不跑 handler）。这条钉的是**运行中**取消：完成路径检测到 CANCELLING 后
    不得只刷新版本然后仍按成功提交 —— 那样用户看到「取消中」，任务却以
    SUCCEEDED 落库并投递成功通知。
    """
    account = await user_factory(roles=["REQUESTER"])
    actor_id = account.id
    async with SessionFactory() as session:
        repo = AgentTaskRepository(session)
        record = await repo.create(actor_id=actor_id, title="运行中取消", question="只读")
        await session.commit()
        task_id = record.id

    cancel_requested: list[bool] = []

    async def handler(snapshot) -> dict[str, object]:
        async with SessionFactory() as session:
            repo = AgentTaskRepository(session)
            saved = await repo.request_cancel(
                task_id=task_id,
                actor_id=actor_id,
                expected_version=snapshot.version,
            )
            await session.commit()
        cancel_requested.append(saved)
        return {"answer": "探针回答"}

    runner = AgentTaskRunner(
        session_factory=SessionFactory,
        handler=handler,
        worker_id="midrun-cancel-worker",
        heartbeat_seconds=LEASE_SECONDS,
    )
    assert await runner.run_once() is True
    assert cancel_requested == [True]

    async with SessionFactory() as session:
        stored = await session.get(AgentTaskRecord, task_id)
        events = set(
            (
                await session.execute(
                    select(AgentTaskEventRecord.event_type).where(
                        AgentTaskEventRecord.task_id == task_id
                    )
                )
            ).scalars()
        )
    assert stored is not None
    assert stored.status == "CANCELLED", f"终态应为 CANCELLED，实际 {stored.status}"
    assert stored.result is None
    assert "TASK_SUCCEEDED" not in events


@pytest.mark.integration
async def test_queued_task_cancels_immediately(user_factory) -> None:
    account = await user_factory(roles=["REQUESTER"])
    actor_id = account.id
    async with SessionFactory() as session:
        repo = AgentTaskRepository(session)
        record = await repo.create(actor_id=actor_id, title="排队取消", question="只读")
        await session.commit()
        task_id = record.id
        assert await repo.cancel_queued(
            task_id=task_id,
            actor_id=actor_id,
            expected_version=int(record.version),
        )
        await session.commit()

    async with SessionFactory() as session:
        stored = await session.get(AgentTaskRecord, task_id)
    assert stored is not None and stored.status == "CANCELLED"
