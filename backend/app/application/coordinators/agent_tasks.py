"""持久 Agent 任务的用例与 Worker 执行边界。"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from sqlalchemy import select

from app.application.idempotency import IdempotencyCoordinator
from app.domain.agent_task import (
    LEASE_SECONDS,
    MAX_ACTIVE_TASKS_PER_USER,
    TASK_CANCELLING,
    TASK_FAILED,
    TASK_QUEUED,
    TASK_RUNNING,
    TASK_SUCCEEDED,
)
from app.domain.model_resilience import model_failure_reason
from app.errors import ConflictError, NotFoundError
from app.infrastructure.records.agent_task import AgentTaskRecord
from app.infrastructure.repositories.agent_task_repo import AgentTaskRepository

TaskHandler = Callable[["AgentTaskSnapshot"], Awaitable[dict[str, Any]]]

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class AgentTaskSnapshot:
    id: uuid.UUID
    actor_id: uuid.UUID
    title: str
    question: str
    attempt: int
    version: int
    worker_id: str
    created_at: datetime | None = None


class UnitOfWork(Protocol):
    async def commit(self) -> None: ...

    async def rollback(self) -> None: ...


class AgentTasksCoordinator:
    def __init__(
        self,
        *,
        tasks: AgentTaskRepository,
        idempotency: IdempotencyCoordinator,
        uow: UnitOfWork,
    ) -> None:
        self._tasks = tasks
        self._idempotency = idempotency
        self._uow = uow

    async def create_atomic(
        self,
        *,
        actor_id: uuid.UUID,
        title: str,
        question: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        async def work() -> dict[str, Any]:
            await self._tasks.acquire_actor_quota_lock(actor_id=actor_id)
            if await self._tasks.active_count(actor_id=actor_id) >= (
                MAX_ACTIVE_TASKS_PER_USER
            ):
                raise ConflictError(
                    f"每个用户最多同时有 {MAX_ACTIVE_TASKS_PER_USER} 个活跃任务"
                )
            record = await self._tasks.create(
                actor_id=actor_id, title=title, question=question
            )
            await self._uow.commit()
            return _task_payload(record)

        result = await self._idempotency.run(
            actor_id=actor_id,
            scope="POST:/api/v1/agent-tasks",
            key=idempotency_key,
            payload={"title": title, "question": question},
            work=work,
            dump=lambda value: value,
        )
        return result.value

    async def list_tasks(
        self,
        *,
        actor_id: uuid.UUID,
        is_admin: bool,
        actor_filter: uuid.UUID | None = None,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        effective_actor = actor_filter if is_admin else actor_id
        rows, total = await self._tasks.list_tasks(
            actor_id=effective_actor,
            status=status,
            limit=max(1, min(limit, 100)),
            offset=max(0, offset),
        )
        return [_task_payload(row) for row in rows], total

    async def get_task(
        self, *, task_id: uuid.UUID, actor_id: uuid.UUID, is_admin: bool
    ) -> dict[str, Any]:
        record = await self._get_visible(task_id, actor_id=actor_id, is_admin=is_admin)
        return {
            **_task_payload(record),
            "events": [
                _event_payload(event)
                for event in await self._tasks.events(task_id=record.id)
            ],
        }

    async def cancel(
        self,
        *,
        task_id: uuid.UUID,
        actor_id: uuid.UUID,
        is_admin: bool,
        expected_version: int,
    ) -> dict[str, Any]:
        record = await self._get_visible(task_id, actor_id=actor_id, is_admin=is_admin)
        effective_actor = actor_id
        if is_admin and record.actor_id != actor_id:
            # 管理员可停任意任务，事件 actor 记为任务所有者；版本栅栏不变。
            effective_actor = record.actor_id
        if record.status not in {TASK_QUEUED, TASK_RUNNING}:
            raise ConflictError(f"任务状态是 {record.status}，不能取消")
        if record.status == TASK_QUEUED:
            updated = await self._tasks.cancel_queued(
                task_id=record.id,
                actor_id=effective_actor,
                expected_version=expected_version,
            )
        else:
            updated = await self._tasks.request_cancel(
                task_id=record.id,
                actor_id=effective_actor,
                expected_version=expected_version,
            )
        if not updated:
            raise ConflictError("任务已被其他请求处理，请刷新后重试")
        await self._uow.commit()
        return _task_payload(
            await self._get_visible(
                record.id,
                actor_id=actor_id,
                is_admin=True,
                populate_existing=True,
            )
        )

    async def resume(
        self,
        *,
        task_id: uuid.UUID,
        actor_id: uuid.UUID,
        expected_version: int,
    ) -> dict[str, Any]:
        record = await self._get_visible(task_id, actor_id=actor_id, is_admin=False)
        if not await self._tasks.resume_waiting(
            task_id=record.id,
            actor_id=actor_id,
            expected_version=expected_version,
        ):
            raise ConflictError("任务不在等待输入状态，或已被其他请求处理")
        await self._uow.commit()
        return _task_payload(
            await self._get_visible(
                record.id,
                actor_id=actor_id,
                is_admin=False,
                populate_existing=True,
            )
        )

    async def list_notifications(
        self, *, actor_id: uuid.UUID, after_seq: int, limit: int = 50
    ) -> dict[str, Any]:
        scanned = await self._tasks.notification_events(
            actor_id=actor_id,
            after_seq=max(0, after_seq),
            limit=max(1, min(limit, 100)),
        )
        latest_by_task: dict[uuid.UUID, Any] = {}
        for event in scanned:
            latest_by_task[event.task_id] = event
        items = [
            {
                "notification_id": str(event.seq),
                "task_id": str(event.task_id),
                "title": event.payload.get("title") if event.payload else None,
                "event_type": event.event_type,
                "status": event.to_status,
                "created_at": event.created_at.isoformat(),
            }
            for event in sorted(latest_by_task.values(), key=lambda item: item.seq)
        ]
        return {
            "items": items,
            "next_seq": max((int(event.seq) for event in scanned), default=max(0, after_seq)),
            "has_more": len(scanned) == max(1, min(limit, 100)),
        }

    async def _get_visible(
        self,
        task_id: uuid.UUID,
        *,
        actor_id: uuid.UUID,
        is_admin: bool,
        populate_existing: bool = False,
    ):
        record = await self._tasks.get(
            task_id, populate_existing=populate_existing
        )
        if record is None or (not is_admin and record.actor_id != actor_id):
            raise NotFoundError("Agent 任务不存在")
        return record


def _task_payload(record: Any) -> dict[str, Any]:
    return {
        "id": str(record.id),
        "actor_id": str(record.actor_id),
        "title": record.title,
        "question": record.question,
        "status": record.status,
        "attempts": int(record.attempts),
        "max_attempts": int(record.max_attempts),
        "version": int(record.version),
        "lease_until": record.lease_until.isoformat() if record.lease_until else None,
        "heartbeat_at": record.heartbeat_at.isoformat() if record.heartbeat_at else None,
        "claimed_by": record.claimed_by,
        "started_at": record.started_at.isoformat() if record.started_at else None,
        "finished_at": record.finished_at.isoformat() if record.finished_at else None,
        "result": record.result,
        "failure_reason": record.failure_reason,
        "created_at": record.created_at.isoformat(),
        "updated_at": record.updated_at.isoformat(),
    }


def _event_payload(record: Any) -> dict[str, Any]:
    return {
        "id": str(record.id),
        "task_id": str(record.task_id),
        "seq": int(record.seq),
        "event_type": record.event_type,
        "from_status": record.from_status,
        "to_status": record.to_status,
        "actor_id": str(record.actor_id) if record.actor_id else None,
        "payload": record.payload,
        "created_at": record.created_at.isoformat(),
    }


class AgentTaskRunner:
    """认领、心跳、取消检查、结果提交；业务执行由只读 handler 注入。"""

    def __init__(
        self,
        *,
        session_factory: Callable[[], Any],
        handler: TaskHandler,
        worker_id: str,
        heartbeat_seconds: float = LEASE_SECONDS / 3,
    ) -> None:
        self._factory = session_factory
        self._handler = handler
        self._worker_id = worker_id
        self._heartbeat_seconds = heartbeat_seconds

    async def run_once(self) -> bool:
        """认领并执行一个任务；没有可认领任务返回 False。"""
        import asyncio

        async with self._factory() as session:
            repo = AgentTaskRepository(session)
            statement = (
                select(AgentTaskRecord)
                .where(
                    AgentTaskRecord.status == TASK_CANCELLING,
                    AgentTaskRecord.claimed_by == self._worker_id,
                )
                .order_by(AgentTaskRecord.updated_at, AgentTaskRecord.id)
                .limit(1)
            )
            cancelling = (await session.scalars(statement)).first()
            if cancelling is not None:
                task_id = cancelling.id
                version = int(cancelling.version)
                saved = await repo.finish(
                    task_id=task_id,
                    expected_version=version,
                    status=TASK_CANCELLING,
                    worker_id=self._worker_id,
                )
                if not saved:
                    await session.rollback()
                    return False
                await session.commit()
                return True

        async with self._factory() as session:
            repo = AgentTaskRepository(session)
            record = await repo.claim_next(worker_id=self._worker_id)
            if record is None:
                await session.rollback()
                return False
            task_id = record.id
            actor_id = record.actor_id
            title = record.title
            question = record.question
            attempt = int(record.attempts)
            version = int(record.version)
            await session.commit()

        async def heartbeat() -> None:
            nonlocal version
            while True:
                await asyncio.sleep(self._heartbeat_seconds)
                try:
                    async with self._factory() as session:
                        repo = AgentTaskRepository(session)
                        saved = await repo.heartbeat(
                            task_id=task_id,
                            expected_version=version,
                            worker_id=self._worker_id,
                        )
                        if saved:
                            version += 1
                            await session.commit()
                        else:
                            await session.rollback()
                            return
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    # 单次心跳失败不掀翻执行（2026-12-22 审查 1.6）：数据库抖动
                    # 时停止续约即可 —— 租约到期后 finish() 的版本栅栏会兜底
                    # 判胜负。异常要是从这里抛出去，收尾的 `await beat` 会把它
                    # 再抛一遍，成功的结果也会被盖成失败。
                    _LOGGER.warning("任务 %s 心跳失败，停止续约：%s", task_id, exc)
                    return

        beat = asyncio.create_task(heartbeat())
        try:
            snapshot = AgentTaskSnapshot(
                id=task_id,
                actor_id=actor_id,
                title=title,
                question=question,
                attempt=attempt,
                version=version,
                worker_id=self._worker_id,
                created_at=record.created_at,
            )
            value = await self._handler(snapshot)
            if isinstance(value, Mapping) and value.get("waiting_input") is True:
                async with self._factory() as session:
                    repo = AgentTaskRepository(session)
                    saved = await repo.release_for_input(
                        task_id=task_id,
                        expected_version=version,
                        worker_id=self._worker_id,
                    )
                    if not saved:
                        raise ConflictError("任务已被取消或租约易主")
                    await session.commit()
                return True
            final_status = TASK_SUCCEEDED
        except Exception as exc:  # noqa: BLE001 - Worker 显式归类后继续退出
            final_status = TASK_FAILED
            value = None
            # 固定话术落库（2C.5 / #34）：`failure_reason` 会进任务列表与前端展示，
            # 异常原文可能带内部路径/上游地址；原文只进日志供排障。
            _LOGGER.warning("任务 %s 执行失败：%s", task_id, exc, exc_info=exc)
            failure_reason: str | None = (
                f"任务执行失败：{model_failure_reason(exc)}"
            )
        else:
            failure_reason = None
        finally:
            beat.cancel()
            try:
                await beat
            except asyncio.CancelledError:
                pass
            except Exception as exc:  # noqa: BLE001
                # 心跳任务自身的异常不得盖过执行结果（2026-12-22 审查 1.6）：
                # 正常路径 beat 已被 cancel；它带病退出说明数据库在抖，
                # 这里只记日志，收尾照常走 finish() 的条件更新兜底。
                _LOGGER.warning("任务 %s 心跳任务退出：%s", task_id, exc)

        async with self._factory() as session:
            repo = AgentTaskRepository(session)
            latest = await repo.get(task_id)
            if (
                latest is not None
                and latest.status == TASK_CANCELLING
                and latest.claimed_by == self._worker_id
            ):
                # 运行中收到取消请求：以 CANCELLED 落库（finish 会把 TASK_CANCELLING
                # 翻译成 CANCELLED 且不投 TASK_SUCCEEDED 通知），结果不保留。
                version = int(latest.version)
                final_status = TASK_CANCELLING
                value = None
            saved = await repo.finish(
                task_id=task_id,
                expected_version=version,
                status=final_status,
                result=dict(value) if isinstance(value, Mapping) else None,
                failure_reason=failure_reason,
                worker_id=self._worker_id,
            )
            if not saved:
                await session.rollback()
                return False
            await session.commit()
        return True
