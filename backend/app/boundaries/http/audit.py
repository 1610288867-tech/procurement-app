"""管理员审计日志（批次 A2）。

只读。写入只发生在业务协调者的 commit 之前（见 `application/coordinators/audit.py`），
这里没有任何 update / delete 入口 —— 能改就等于没有审计。

可见性：整组 `ADMIN`。审计里有"谁改了预算/审批策略/账号"，不是普通员工的记录。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.coordinators.audit import AuditCoordinator
from app.boundaries.deps import CurrentUser, require_roles
from app.database import get_session
from app.domain.permissions import ROLE_ADMIN
from app.infrastructure.repositories.audit_repo import AuditLogRepository

router = APIRouter(
    prefix="/api/v1/admin/audit",
    tags=["管理员·审计"],
    dependencies=[Depends(require_roles(ROLE_ADMIN))],
)

SessionDep = Annotated[AsyncSession, Depends(get_session)]


class AuditLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    occurred_at: datetime
    request_id: str | None = None
    actor_id: uuid.UUID | None = None
    actor_role: str | None = None
    action: str
    target_type: str
    target_id: str | None = None
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None


class AuditListOut(BaseModel):
    items: list[AuditLogOut]
    total: int
    limit: int
    offset: int


def audit_coordinator(session: AsyncSession) -> AuditCoordinator:
    return AuditCoordinator(logs=AuditLogRepository(session))


@router.get("", response_model=AuditListOut, summary="管理动作审计（只读）")
async def list_audit_logs(
    session: SessionDep,
    _user: CurrentUser,
    action: Annotated[str | None, Query(max_length=64)] = None,
    actor: Annotated[uuid.UUID | None, Query(description="按操作人筛")] = None,
    target_type: Annotated[str | None, Query(max_length=32)] = None,
    target_id: Annotated[str | None, Query(max_length=64)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AuditListOut:
    rows, total = await audit_coordinator(session).list_logs(
        action=action,
        actor_id=actor,
        target_type=target_type,
        target_id=target_id,
        limit=limit,
        offset=offset,
    )
    return AuditListOut(
        items=[AuditLogOut.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )
