"""全链路跟踪（只读）的 HTTP 边界（2026-12-02 阶段二.4）。

权限语义与申请详情一致：范围外 404，不泄露存在性。
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter

from app.application.coordinators.tracking import TrackingCoordinator
from app.boundaries.deps import CurrentUser, SessionDep
from app.infrastructure.repositories.catalog_repo import CatalogRepository

router = APIRouter(prefix='/api/v1/requests', tags=['全链路跟踪'])


@router.get(
    '/{request_id}/tracking',
    summary='采购全链路跟踪（只读）',
    responses={404: {'description': '不存在，或不在当前用户的可见范围内'}},
)
async def get_tracking(request_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> dict:
    coordinator = TrackingCoordinator(session, CatalogRepository(session))
    return await coordinator.tracking(
        request_id,
        actor_id=user.id,
        roles=list(user.roles),
        department_id=user.department_id,
    )
