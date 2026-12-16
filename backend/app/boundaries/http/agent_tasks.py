"""统一 Agent 任务中心：start / list / detail / cancel / resume。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.application.coordinators.agent_tasks import AgentTasksCoordinator
from app.application.idempotency import IdempotencyCoordinator
from app.boundaries.deps import CurrentUser, SessionDep
from app.boundaries.http.requests import idempotency_key
from app.database import SessionFactory
from app.domain.agent_task import TASK_STATUSES
from app.infrastructure.repositories.agent_task_repo import AgentTaskRepository

router = APIRouter(prefix="/api/v1/agent-tasks", tags=["Agent 任务中心"])


class AgentTaskEventOut(BaseModel):
    id: uuid.UUID
    task_id: uuid.UUID
    seq: int
    event_type: str
    from_status: str | None
    to_status: str | None
    actor_id: uuid.UUID | None
    payload: dict[str, Any]
    created_at: datetime


class AgentTaskOut(BaseModel):
    id: uuid.UUID
    actor_id: uuid.UUID
    title: str
    question: str
    status: str
    attempts: int
    max_attempts: int
    version: int
    lease_until: datetime | None
    heartbeat_at: datetime | None
    claimed_by: str | None
    started_at: datetime | None
    finished_at: datetime | None
    result: dict[str, Any] | None
    failure_reason: str | None
    created_at: datetime
    updated_at: datetime


class AgentTaskDetailOut(AgentTaskOut):
    events: list[AgentTaskEventOut]


class AgentTaskListOut(BaseModel):
    items: list[AgentTaskOut]
    total: int
    limit: int
    offset: int


class AgentTaskNotificationOut(BaseModel):
    notification_id: str
    task_id: uuid.UUID
    title: str | None
    event_type: str
    status: str
    created_at: datetime


class AgentTaskNotificationListOut(BaseModel):
    items: list[AgentTaskNotificationOut]
    next_seq: int
    has_more: bool


class StartTaskIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    question: str = Field(min_length=2, max_length=4000)


class TaskVersionIn(BaseModel):
    version: int


def coordinator(session: SessionDep) -> AgentTasksCoordinator:
    return AgentTasksCoordinator(
        tasks=AgentTaskRepository(session),
        idempotency=IdempotencyCoordinator(
            claim_session_factory=SessionFactory, session=session
        ),
        uow=session,
    )


def _visible_actor(user: CurrentUser) -> uuid.UUID | None:
    return None if user.has_any("ADMIN") else user.id


@router.post("", response_model=AgentTaskOut, status_code=201)
async def start_task(
    payload: StartTaskIn,
    user: CurrentUser,
    session: SessionDep,
    key: Annotated[str, Depends(idempotency_key)],
) -> AgentTaskOut:
    return AgentTaskOut.model_validate(
        await coordinator(session).create_atomic(
            actor_id=user.id,
            title=payload.title,
            question=payload.question,
            idempotency_key=key,
        )
    )


@router.get("", response_model=AgentTaskListOut)
async def list_tasks(
    user: CurrentUser,
    session: SessionDep,
    status: Annotated[str | None, Query()] = None,
    actor: Annotated[uuid.UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AgentTaskListOut:
    if status is not None and status not in TASK_STATUSES:
        raise _bad_status()
    rows, total = await coordinator(session).list_tasks(
        actor_id=user.id,
        is_admin=user.has_any("ADMIN"),
        actor_filter=actor,
        status=status,
        limit=limit,
        offset=offset,
    )
    return AgentTaskListOut(
        items=[AgentTaskOut.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


def _bad_status():
    from app.errors import BusinessError

    return BusinessError("未知任务状态", status_code=422, code="INVALID_TASK_STATUS")


@router.get("/notifications", response_model=AgentTaskNotificationListOut)
async def list_notifications(
    user: CurrentUser,
    session: SessionDep,
    after_seq: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> AgentTaskNotificationListOut:
    return AgentTaskNotificationListOut.model_validate(
        await coordinator(session).list_notifications(
            actor_id=user.id,
            after_seq=after_seq,
            limit=limit,
        )
    )


@router.get("/{task_id}", response_model=AgentTaskDetailOut)
async def get_task(
    task_id: uuid.UUID, user: CurrentUser, session: SessionDep
) -> AgentTaskDetailOut:
    return AgentTaskDetailOut.model_validate(
        await coordinator(session).get_task(
            task_id=task_id,
            actor_id=user.id,
            is_admin=user.has_any("ADMIN"),
        )
    )


@router.post("/{task_id}/cancel", response_model=AgentTaskOut)
async def cancel_task(
    task_id: uuid.UUID,
    payload: TaskVersionIn,
    user: CurrentUser,
    session: SessionDep,
) -> AgentTaskOut:
    return AgentTaskOut.model_validate(
        await coordinator(session).cancel(
            task_id=task_id,
            actor_id=user.id,
            is_admin=user.has_any("ADMIN"),
            expected_version=payload.version,
        )
    )


@router.post("/{task_id}/resume", response_model=AgentTaskOut)
async def resume_task(
    task_id: uuid.UUID,
    payload: TaskVersionIn,
    user: CurrentUser,
    session: SessionDep,
) -> AgentTaskOut:
    return AgentTaskOut.model_validate(
        await coordinator(session).resume(
            task_id=task_id,
            actor_id=user.id,
            expected_version=payload.version,
        )
    )
