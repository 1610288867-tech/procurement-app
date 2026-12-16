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
