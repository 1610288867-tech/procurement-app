"""H-010 AI/Agent 指标面板（仅 ADMIN，只读）。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.coordinators.ai_metrics import AiMetricsCoordinator
from app.boundaries.deps import CurrentUser, require_roles
from app.database import get_session
from app.domain.permissions import ROLE_ADMIN
from app.infrastructure.repositories.ai_metrics_repo import RECENT_LIMIT, AiMetricsRepository

router = APIRouter(
    prefix="/api/v1/admin/ai-metrics",
    tags=["管理员·AI 指标"],
    dependencies=[Depends(require_roles(ROLE_ADMIN))],
)

SessionDep = Annotated[AsyncSession, Depends(get_session)]


class AiMetricsOut(BaseModel):
    scope: dict[str, int]
    chat: dict[str, object]
    agent: dict[str, object]


def ai_metrics_coordinator(session: SessionDep) -> AiMetricsCoordinator:
    return AiMetricsCoordinator(repository=AiMetricsRepository(session))


@router.get("", response_model=AiMetricsOut)
async def ai_metrics_panel(
    session: SessionDep,
    user: CurrentUser,
    limit: int = Query(default=RECENT_LIMIT, ge=1, le=RECENT_LIMIT),
) -> AiMetricsOut:
    """最近回答与 Agent 运行的只读面板；`unknown_count` 不用 0 冒充未知。"""
    body = await ai_metrics_coordinator(session).panel(limit=limit)
    return AiMetricsOut.model_validate(body)
