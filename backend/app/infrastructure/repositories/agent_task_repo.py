"""PostgreSQL 任务队列：SKIP LOCKED 认领与版本栅栏；仓库只 flush。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.agent_task import (
    ACTIVE_TASK_STATUSES,
    LEASE_SECONDS,
    MAX_ATTEMPTS,
    TASK_CANCELLED,
    TASK_CANCELLING,
    TASK_FAILED,
    TASK_QUEUED,
    TASK_RUNNING,
    TASK_SUCCEEDED,
    TASK_WAITING_INPUT,
)
from app.infrastructure.records.agent_task import AgentTaskEventRecord, AgentTaskRecord
from app.infrastructure.repositories.event_outbox_repo import EventOutboxRepository


class AgentTaskRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def acquire_actor_quota_lock(self, *, actor_id: uuid.UUID) -> None:
        """事务级用户锁：把活跃数检查和插入串行化，消除先查再写竞争。"""

        await self.session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:actor_key, 0))"),
            {"actor_key": str(actor_id)},
        )

    async def create(
        self,
        *,
        actor_id: uuid.UUID,
        title: str,
        question: str,
        max_attempts: int = MAX_ATTEMPTS,
    ) -> AgentTaskRecord:
        record = AgentTaskRecord(
            actor_id=actor_id,
            title=title,
            question=question,
            status=TASK_QUEUED,
            max_attempts=max_attempts,
        )
        self.session.add(record)
        await self.session.flush()
        await self.append_event(
            task_id=record.id,
            event_type="TASK_CREATED",
            from_status=None,
            to_status=TASK_QUEUED,
            actor_id=actor_id,
            payload={"title": title},
        )
        return record

    async def append_event(
        self,
        *,
        task_id: uuid.UUID,
        event_type: str,
        from_status: str | None,
        to_status: str | None,
        actor_id: uuid.UUID | None,
        payload: dict[str, Any] | None = None,
    ) -> AgentTaskEventRecord:
        record = AgentTaskEventRecord(
            task_id=task_id,
            event_type=event_type,
            from_status=from_status,
            to_status=to_status,
            actor_id=actor_id,
            payload=payload or {},
        )
        self.session.add(record)
        await self.session.flush()
        return record

    async def get(
        self, task_id: uuid.UUID, *, populate_existing: bool = False
    ) -> AgentTaskRecord | None:
        if not populate_existing:
            return await self.session.get(AgentTaskRecord, task_id)
        statement = (
            select(AgentTaskRecord)
            .where(AgentTaskRecord.id == task_id)
            .execution_options(populate_existing=True)
        )
        return (await self.session.scalars(statement)).one_or_none()

    async def active_count(self, *, actor_id: uuid.UUID) -> int:
        statement = (
            select(func.count())
            .select_from(AgentTaskRecord)
            .where(
                AgentTaskRecord.actor_id == actor_id,
                AgentTaskRecord.status.in_(ACTIVE_TASK_STATUSES),
            )
        )
        return int((await self.session.scalar(statement)) or 0)

    async def list_tasks(
        self,
        *,
        actor_id: uuid.UUID | None = None,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[AgentTaskRecord], int]:
        conditions = []
        if actor_id is not None:
            conditions.append(AgentTaskRecord.actor_id == actor_id)
        if status is not None:
            conditions.append(AgentTaskRecord.status == status)
        total_statement = select(func.count()).select_from(AgentTaskRecord)
        if conditions:
            total_statement = total_statement.where(*conditions)
        total = int((await self.session.scalar(total_statement)) or 0)
        statement = select(AgentTaskRecord).order_by(
            AgentTaskRecord.created_at.desc(), AgentTaskRecord.id.desc()
        )
        if conditions:
            statement = statement.where(*conditions)
        rows = list(
            (await self.session.scalars(statement.limit(limit).offset(offset))).all()
        )
        return rows, total

    async def claim_next(
        self, *, worker_id: str, now: datetime | None = None
    ) -> AgentTaskRecord | None:
        """原子认领下一个排队或过期 RUNNING 任务；第二个 Worker 拿不到同一行。"""
        current = now or datetime.now(UTC)
        selectable = (
            select(AgentTaskRecord)
            .where(
                AgentTaskRecord.attempts < AgentTaskRecord.max_attempts,
                (AgentTaskRecord.status == TASK_QUEUED)
                | (
                    (AgentTaskRecord.status == TASK_RUNNING)
                    & (AgentTaskRecord.lease_until < current)
                ),
            )
            .order_by(AgentTaskRecord.created_at, AgentTaskRecord.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        record = (await self.session.scalars(selectable)).first()
        if record is None:
            return None
        previous_status = record.status
        recovered = previous_status == TASK_RUNNING
        record.status = TASK_RUNNING
        record.attempts += 1
        record.version += 1
        record.claimed_by = worker_id
        record.lease_until = current + timedelta(seconds=LEASE_SECONDS)
        record.heartbeat_at = current
        record.started_at = record.started_at or current
        record.finished_at = None
        record.failure_reason = None
        await self.session.flush()
        await self.append_event(
            task_id=record.id,
            event_type="TASK_RECOVERED" if recovered else "TASK_CLAIMED",
            from_status=previous_status,
            to_status=TASK_RUNNING,
            actor_id=None,
            payload={"worker_id": worker_id, "attempt": record.attempts},
        )
        return record

    async def heartbeat(
        self, *, task_id: uuid.UUID, expected_version: int, worker_id: str
    ) -> bool:
        current = datetime.now(UTC)
        statement = (
            update(AgentTaskRecord)
            .where(
                AgentTaskRecord.id == task_id,
                AgentTaskRecord.version == expected_version,
                AgentTaskRecord.status == TASK_RUNNING,
                AgentTaskRecord.claimed_by == worker_id,
            )
            .values(
                heartbeat_at=current,
                lease_until=current + timedelta(seconds=LEASE_SECONDS),
                version=AgentTaskRecord.version + 1,
            )
            .returning(AgentTaskRecord.version)
            .execution_options(synchronize_session=False)
        )
        result = await self.session.execute(statement)
        return result.scalar_one_or_none() is not None

    async def request_cancel(
        self, *, task_id: uuid.UUID, actor_id: uuid.UUID, expected_version: int
    ) -> bool:
        statement = (
            update(AgentTaskRecord)
            .where(
                AgentTaskRecord.id == task_id,
                AgentTaskRecord.actor_id == actor_id,
                AgentTaskRecord.version == expected_version,
                AgentTaskRecord.status.in_((TASK_QUEUED, TASK_RUNNING)),
            )
            .values(status=TASK_CANCELLING, version=AgentTaskRecord.version + 1)
            .returning(AgentTaskRecord.id)
            .execution_options(synchronize_session=False)
        )
        result = await self.session.execute(statement)
        updated = result.scalar_one_or_none() is not None
        if updated:
            await self.append_event(
                task_id=task_id,
                event_type="TASK_CANCEL_REQUESTED",
                from_status=TASK_RUNNING,
                to_status=TASK_CANCELLING,
                actor_id=actor_id,
                payload={},
            )
        return updated

    async def cancel_queued(
        self, *, task_id: uuid.UUID, actor_id: uuid.UUID, expected_version: int
    ) -> bool:
        """排队中的任务可直接终态取消，不留下等待 Worker 的 CANCELLING。"""
        statement = (
            update(AgentTaskRecord)
            .where(
                AgentTaskRecord.id == task_id,
                AgentTaskRecord.actor_id == actor_id,
                AgentTaskRecord.version == expected_version,
                AgentTaskRecord.status == TASK_QUEUED,
            )
            .values(
                status=TASK_CANCELLED,
                finished_at=datetime.now(UTC),
                version=AgentTaskRecord.version + 1,
            )
            .returning(AgentTaskRecord.id)
            .execution_options(synchronize_session=False)
        )
        result = await self.session.execute(statement)
        updated = result.scalar_one_or_none() is not None
        if updated:
            await self.append_event(
                task_id=task_id,
                event_type="TASK_CANCELLED",
                from_status=TASK_QUEUED,
                to_status=TASK_CANCELLED,
                actor_id=actor_id,
                payload={},
            )
        return updated

    async def finish(
        self,
        *,
        task_id: uuid.UUID,
        expected_version: int,
        status: str,
        result: dict[str, Any] | None = None,
        failure_reason: str | None = None,
        worker_id: str | None = None,
    ) -> bool:
        current = datetime.now(UTC)
        conditions = [
            AgentTaskRecord.id == task_id,
            AgentTaskRecord.version == expected_version,
            AgentTaskRecord.status.in_((TASK_RUNNING, TASK_CANCELLING)),
        ]
        if worker_id is not None:
            conditions.append(AgentTaskRecord.claimed_by == worker_id)
        statement = (
            update(AgentTaskRecord)
            .where(*conditions)
            .values(
                status=TASK_CANCELLED if status == TASK_CANCELLING else status,
                result=result,
                failure_reason=failure_reason,
                claimed_by=None,
                lease_until=None,
                finished_at=current,
                version=AgentTaskRecord.version + 1,
            )
            .returning(AgentTaskRecord.id)
            .execution_options(synchronize_session=False)
        )
        saved = await self.session.execute(statement)
        updated = saved.scalar_one_or_none() is not None
        if updated:
            final = TASK_CANCELLED if status == TASK_CANCELLING else status
            event = await self.append_event(
                task_id=task_id,
                event_type=f"TASK_{final}",
                from_status=TASK_RUNNING,
                to_status=final,
                actor_id=None,
                payload={"worker_id": worker_id, "failure_reason": failure_reason},
            )
            if final in {TASK_SUCCEEDED, TASK_FAILED}:
                task = await self.session.get(AgentTaskRecord, task_id)
                if task is not None:  # pragma: no cover - 更新成功后必有一行
                    await EventOutboxRepository(self.session).route_task(
                        event_id=event.id,
                        event_type=event.event_type,
                        source_event_seq=int(event.seq),
                        task_id=task.id,
                        actor_id=task.actor_id,
                        title=task.title,
                        payload=dict(event.payload or {}),
                    )
        return updated

    async def release_for_input(
        self, *, task_id: uuid.UUID, expected_version: int, worker_id: str
    ) -> bool:
        statement = (
            update(AgentTaskRecord)
            .where(
                AgentTaskRecord.id == task_id,
                AgentTaskRecord.version == expected_version,
                AgentTaskRecord.status == TASK_RUNNING,
                AgentTaskRecord.claimed_by == worker_id,
            )
            .values(
                status=TASK_WAITING_INPUT,
                claimed_by=None,
                lease_until=None,
                version=AgentTaskRecord.version + 1,
            )
            .returning(AgentTaskRecord.id)
            .execution_options(synchronize_session=False)
        )
        result = await self.session.execute(statement)
        updated = result.scalar_one_or_none() is not None
        if updated:
            await self.append_event(
                task_id=task_id,
                event_type="TASK_WAITING_INPUT",
                from_status=TASK_RUNNING,
                to_status=TASK_WAITING_INPUT,
                actor_id=None,
                payload={},
            )
        return updated

    async def resume_waiting(
        self, *, task_id: uuid.UUID, actor_id: uuid.UUID, expected_version: int
    ) -> bool:
        statement = (
            update(AgentTaskRecord)
            .where(
                AgentTaskRecord.id == task_id,
                AgentTaskRecord.actor_id == actor_id,
                AgentTaskRecord.version == expected_version,
                AgentTaskRecord.status == TASK_WAITING_INPUT,
            )
            .values(status=TASK_QUEUED, version=AgentTaskRecord.version + 1)
            .returning(AgentTaskRecord.id)
            .execution_options(synchronize_session=False)
        )
        result = await self.session.execute(statement)
        updated = result.scalar_one_or_none() is not None
        if updated:
            await self.append_event(
                task_id=task_id,
                event_type="TASK_RESUMED",
                from_status=TASK_WAITING_INPUT,
                to_status=TASK_QUEUED,
                actor_id=actor_id,
                payload={},
            )
        return updated

    async def events(
        self, *, task_id: uuid.UUID, limit: int = 100
    ) -> list[AgentTaskEventRecord]:
        statement = (
            select(AgentTaskEventRecord)
            .where(AgentTaskEventRecord.task_id == task_id)
            .order_by(AgentTaskEventRecord.seq.desc())
            .limit(limit)
        )
        return list((await self.session.scalars(statement)).all())

    async def notification_events(
        self, *, actor_id: uuid.UUID, after_seq: int, limit: int
    ) -> list[AgentTaskEventRecord]:
        statement = (
            select(AgentTaskEventRecord)
            .join(AgentTaskRecord, AgentTaskRecord.id == AgentTaskEventRecord.task_id)
            .where(
                AgentTaskRecord.actor_id == actor_id,
                AgentTaskEventRecord.seq > max(0, after_seq),
                AgentTaskEventRecord.event_type.in_(
                    (
                        "TASK_WAITING_INPUT",
                        "TASK_SUCCEEDED",
                        "TASK_FAILED",
                        "TASK_CANCELLED",
                    )
                ),
            )
            .order_by(AgentTaskEventRecord.seq, AgentTaskEventRecord.id)
            .limit(limit)
        )
        return list((await self.session.scalars(statement)).all())

    # ---------------------------------------- 巡检（审查添加项 6 / RISKS #41）

    async def fail_stuck_tasks(self, *, now: datetime | None = None) -> int:
        """把巡检判死的任务给出**终态**，返回处理条数。

        ============================ 为什么要单独一步 ============================
        `claim_next` 的 `attempts < max_attempts` 过滤意味着：租约过期**且**
        重试次数已用尽的 RUNNING 任务谁都认领不到 —— 无终态、无 failure_reason、
        无通知，还占活跃配额（上限 2 之一）。RISKS #41 的修法就是这里：
        Worker 启动与每轮巡检调用，把这类任务直接判死。

        判死口径（写死，不给开关）：
        - `RUNNING` 且租约过期且重试用尽 → **FAILED**（带原因），
          并照 `finish()` 的路径给任务主人发通知（Outbox）；
        - `CANCELLING` 且租约过期 → **CANCELLED**：用户要的就是取消，
          只是 Worker 死在半路没执行完 —— 补上用户想要的结果。

        行锁 `FOR UPDATE SKIP LOCKED`：两个 Worker 同时巡检不会重复判死。
        """
        current = now or datetime.now(UTC)
        exhausted = AgentTaskRecord.attempts >= AgentTaskRecord.max_attempts
        stuck = list(
            (
                await self.session.scalars(
                    select(AgentTaskRecord)
                    .where(
                        AgentTaskRecord.lease_until.is_not(None),
                        AgentTaskRecord.lease_until < current,
                        AgentTaskRecord.status.in_([TASK_RUNNING, TASK_CANCELLING]),
                        exhausted | (AgentTaskRecord.status == TASK_CANCELLING),
                    )
                    .with_for_update(skip_locked=True)
                )
            ).all()
        )
        swept = 0
        for record in stuck:
            cancelling = record.status == TASK_CANCELLING
            final = TASK_CANCELLED if cancelling else TASK_FAILED
            previous_status = record.status
            record.status = final
            record.finished_at = current
            record.version += 1
            record.claimed_by = None
            record.lease_until = None
            if not cancelling:
                record.failure_reason = (
                    "任务执行超过租约且重试次数已用尽，被巡检判为失败（RISKS #41 巡检）"
                )
            event = await self.append_event(
                task_id=record.id,
                event_type=f"TASK_{final}",
                from_status=previous_status,
                to_status=final,
                actor_id=None,
                payload={
                    "swept": True,
                    "failure_reason": record.failure_reason,
                    "attempt": record.attempts,
                },
            )
            if final == TASK_FAILED:
                await EventOutboxRepository(self.session).route_task(
                    event_id=event.id,
                    event_type=event.event_type,
                    source_event_seq=int(event.seq),
                    task_id=record.id,
                    actor_id=record.actor_id,
                    title=record.title,
                    payload=dict(event.payload or {}),
                )
            swept += 1
        return swept

    async def queue_status_counts(self) -> dict[str, int]:
        """按状态计数（/metrics 的队列深度与卡死 RUNNING 巡检指标用）。"""
        rows = await self.session.execute(
            select(AgentTaskRecord.status, func.count()).group_by(
                AgentTaskRecord.status
            )
        )
        return {status: int(count) for status, count in rows}
