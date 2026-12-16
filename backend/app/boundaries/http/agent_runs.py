"""Agent 运行轨迹（阶段 4）。

============================ 这一组接口的边界 ============================
**只读。** 轨迹的写入者是 Agent 循环（`application/agent.py`，每步 `save_trace`），
这里没有任何"改轨迹/删运行"的入口 —— 轨迹是"当时发生了什么"的证据，
能改就等于没有证据。

============================ 谁能看谁 ============================
- `ADMIN`：全部（内控视角：要能抽查任意一次运行）；
- 其他角色：**只看自己的**。范围过滤写进 `WHERE`（`actor_id == 自己`），
  不是查出来再筛 —— 后者会让 `total` 与分页对不上，且很容易在改代码时漏掉。
- 别人的运行给 **404**（不是 403）：与本仓库其他可见范围口径一致，
  403 等于确认"那条运行存在"。

============================ 为什么不用 `agent_run_id` 当"日志 id" ============================
`agent_runs.id` 是**一次执行**的 id（续跑时不变、被写进 `done` 事件给前端），
不是"一条日志"。所以它是回放的**主键**，不是过滤条件 ——
过滤条件是 `status` / 操作人 / 时间序（列表默认按 `created_at` 倒序）。
"""

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.coordinators.agent_runs import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    AgentRunDetail,
    AgentRunsCoordinator,
    AgentRunStep,
    AgentRunSummary,
)
from app.boundaries.deps import CurrentUser
from app.database import get_session
from app.domain.enums import AgentRunStatus
from app.domain.permissions import ROLE_ADMIN
from app.infrastructure.repositories.agent_run_repo import AgentRunRepository

router = APIRouter(prefix="/api/v1/admin/agent-runs", tags=["管理员·Agent 轨迹"])

RunStatus = AgentRunStatus

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def agent_runs_coordinator(session: AsyncSession) -> AgentRunsCoordinator:
    return AgentRunsCoordinator(runs=AgentRunRepository(session))


class AgentRunStepOut(BaseModel):
    round: int
    kind: str
    detail: str
    call_id: str | None = None
    tool: str | None = None
    arguments: str | None = None
    model_tool_call_deltas: list[dict[str, Any]] | None = None
    duration_ms: float | None = None
    total_tokens: int | None = None


class AgentRunOut(BaseModel):
    id: uuid.UUID
    session_id: uuid.UUID
    actor_id: uuid.UUID
    question: str
    status: AgentRunStatus
    stop_reason: str | None = None
    answer: str | None = None
    steps: int
    created_at: datetime
    updated_at: datetime


class AgentRunListOut(BaseModel):
    items: list[AgentRunOut]
    total: int
    limit: int
    offset: int


class AgentRunDetailOut(AgentRunOut):
    steps_detail: list[AgentRunStepOut]


def _step_out(step: AgentRunStep) -> AgentRunStepOut:
    return AgentRunStepOut(
        round=step.round_no,
        kind=step.kind,
        detail=step.detail,
        call_id=step.call_id,
        tool=step.tool,
        arguments=step.arguments,
        model_tool_call_deltas=(
            list(step.model_tool_call_deltas)
            if step.model_tool_call_deltas is not None
            else None
        ),
        duration_ms=step.duration_ms,
        total_tokens=step.total_tokens,
    )


def _run_out(row: AgentRunSummary) -> AgentRunOut:
    return AgentRunOut(
        id=row.id,
        session_id=row.session_id,
        actor_id=row.actor_id,
        question=row.question,
        status=AgentRunStatus(row.status),
        stop_reason=row.stop_reason,
        answer=row.answer,
        steps=row.steps,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _visible_actor(user: Any) -> uuid.UUID | None:
    """可见范围：管理员 None（全部），其他人 = 自己的 id。"""
    return None if user.has_any(ROLE_ADMIN) else user.id


@router.get("", response_model=AgentRunListOut)
async def list_agent_runs(
    session: SessionDep,
    user: CurrentUser,
    status: Annotated[RunStatus | None, Query(description="按状态筛；不传则全量")] = None,
    actor: Annotated[
        uuid.UUID | None, Query(description="按操作人筛（非管理员会被忽略，只看自己）")
    ] = None,
    limit: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    offset: int = Query(default=0, ge=0),
) -> AgentRunListOut:
    rows, total = await agent_runs_coordinator(session).list_runs(
        status=status,
        limit=limit,
        offset=offset,
        actor_id=_visible_actor(user),
        actor_filter=actor,
    )
    return AgentRunListOut(
        items=[_run_out(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{run_id}", response_model=AgentRunDetailOut)
async def get_agent_run(
    run_id: uuid.UUID, session: SessionDep, user: CurrentUser
) -> AgentRunDetailOut:
    record: AgentRunDetail = await agent_runs_coordinator(session).get_run(
        run_id, actor_id=_visible_actor(user)
    )
    return AgentRunDetailOut(
        **_run_out(record).model_dump(),
        steps_detail=[_step_out(step) for step in record.detail_steps],
    )
