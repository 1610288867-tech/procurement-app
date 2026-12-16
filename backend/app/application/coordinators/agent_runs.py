"""Agent 运行轨迹的只读视图（阶段 4）。

============================ 为什么需要一个"读"的协调者 ============================
`agent_runs` 从 M12++ 起就存在，`trace` 每步覆盖写、`POST /chat {run_id}` 能续跑 ——
但这些能力**只有读代码的人知道**：出问题要 psql 翻 JSONB，给不出"这次为什么这么答"。

这一层只做两件事：把一次运行**列出来**、把它的轨迹**按原顺序摊开**。
不新增写入路径：轨迹的唯一写入者是 `application/agent.py` 的 Agent 循环，
管理端只允许看 —— 这份轨迹正是"当时发生了什么"的证据。

============================ 轨迹的形状 ============================
`trace` 是**可续跑的完整形状**（`round / kind / detail / call_id / tool /
arguments`），不是"给界面看的精简版"。回放直接用它，而不是另存一份简化轨迹：
两套形状迟早对不上，而对不上的那一次，恰恰是排障要看的那一次。

阶段 4 起每个模型步还带 `duration_ms` / `total_tokens`，工具步带 `duration_ms`
（旧行没有这两项 → 这里是 `None`，不是 0：**0 会被读成"没花时间"**）。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.application.ports import AgentRunRepositoryPort, AgentRunView
from app.domain.agent_run import RUN_STATUSES
from app.errors import BusinessError, NotFoundError

#: 一页最多多少条。管理端是"翻着看"的界面，不是导出工具。
MAX_PAGE_SIZE = 100
DEFAULT_PAGE_SIZE = 20


@dataclass(frozen=True)
class AgentRunStep:
    round_no: int
    kind: str
    detail: str
    call_id: str | None
    tool: str | None
    arguments: str | None
    #: 这一步花了多久（毫秒）。旧轨迹没有这个字段 → None（**不是 0**）。
    duration_ms: float | None
    #: 只在 `tool_call` 步保留的原始协议分片；旧轨迹为 None，不补造。
    model_tool_call_deltas: tuple[dict[str, Any], ...] | None
    #: 只有模型步有（工具步为 None）。
    total_tokens: int | None


@dataclass(frozen=True)
class AgentRunSummary:
    id: uuid.UUID
    session_id: uuid.UUID
    actor_id: uuid.UUID
    question: str
    status: str
    stop_reason: str | None
    answer: str | None
    #: `trace` 的条数（工具调用与结果各算一条）。
    steps: int
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class AgentRunDetail(AgentRunSummary):
    detail_steps: tuple[AgentRunStep, ...]


def _number(value: Any, *, cast: type) -> Any:
    """`trace` 里的数字可能是 int/float/None（不同版本写进去的形状）。"""
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, int | float):
        return None
    return cast(value)


def to_step(item: Any) -> AgentRunStep | None:
    """把 `trace` 里的一条转成展示形状；不是 dict 的条目**跳过**（旧版本可能写过字符串）。"""
    if not isinstance(item, dict):
        return None
    kind = item.get("kind")
    if not isinstance(kind, str) or not kind:
        return None
    tool = item.get("tool")
    arguments = item.get("arguments")
    detail = item.get("detail")
    raw_deltas = item.get("model_tool_call_deltas")
    return AgentRunStep(
        round_no=int(_number(item.get("round"), cast=int) or 0),
        kind=kind,
        detail=str(detail) if detail is not None else "",
        call_id=str(item.get("call_id")) if item.get("call_id") is not None else None,
        tool=str(tool) if tool is not None else None,
        arguments=str(arguments) if arguments is not None else None,
        duration_ms=_number(item.get("duration_ms"), cast=float),
        total_tokens=_number(item.get("total_tokens"), cast=int),
        model_tool_call_deltas=(
            tuple(raw_deltas) if isinstance(raw_deltas, list) else None
        ),
    )


def _summary(record: AgentRunView) -> AgentRunSummary:
    trace = record.trace or []
    return AgentRunSummary(
        id=record.id,
        session_id=record.session_id,
        actor_id=record.actor_id,
        question=record.question,
        status=record.status,
        stop_reason=record.stop_reason,
        answer=record.answer,
        steps=len(trace),
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


class AgentRunsCoordinator:
    def __init__(self, *, runs: AgentRunRepositoryPort) -> None:
        self._runs = runs

    async def list_runs(
        self,
        *,
        status: str | None = None,
        limit: int = DEFAULT_PAGE_SIZE,
        offset: int = 0,
        actor_id: uuid.UUID | None = None,
        actor_filter: uuid.UUID | None = None,
    ) -> tuple[Sequence[AgentRunSummary], int]:
        """列运行。`actor_id` 是**可见范围**（None = 全部），`actor_filter` 是按操作人筛。

        两者必须分开：前者由调用者身份推出、调用方改不了；后者是查询参数。
        合并成一个参数就会出现"顺手把可见范围改成别人"的洞（M4 的判决写进 WHERE 同理）。
        """
        if status is not None and status not in RUN_STATUSES:
            raise BusinessError(
                f"未知的运行状态：{status}",
                status_code=422,
                code="INVALID_RUN_STATUS",
            )
        page_size = max(1, min(limit, MAX_PAGE_SIZE))
        effective_actor = actor_filter if actor_id is None else actor_id
        rows = await self._runs.list_runs(
            status=status, limit=page_size, offset=max(0, offset), actor_id=effective_actor
        )
        total = await self._runs.count_runs(status=status, actor_id=effective_actor)
        return [_summary(row) for row in rows], total

    async def get_run(
        self, run_id: uuid.UUID, *, actor_id: uuid.UUID | None = None
    ) -> AgentRunDetail:
        """取一次运行。`actor_id` 不为 None 时只能取自己的 —— 别人的给 **404**。

        为什么是 404 而不是 403：与全仓库口径一致 —— 可见范围外的东西"从来不存在"，
        403 反而确认了"有一条别人的运行、它存在"。
        """
        record = await self._runs.get(run_id)
        if record is None or (actor_id is not None and record.actor_id != actor_id):
            raise NotFoundError(f"Agent 运行不存在：{run_id}")
        steps = tuple(
            step for step in (to_step(item) for item in (record.trace or [])) if step
        )
        base = _summary(record)
        return AgentRunDetail(
            id=base.id,
            session_id=base.session_id,
            actor_id=base.actor_id,
            question=base.question,
            status=base.status,
            stop_reason=base.stop_reason,
            answer=base.answer,
            steps=base.steps,
            created_at=base.created_at,
            updated_at=base.updated_at,
            detail_steps=steps,
        )
