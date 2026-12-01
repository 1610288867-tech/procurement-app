"""提交前预演与内控证据包的只读控制接口。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.application.coordinators.control_evidence import ControlEvidenceCoordinator
from app.boundaries.deps import CurrentUser, SessionDep
from app.boundaries.http.approvals import approval_coordinator
from app.boundaries.http.requests import purchase_coordinator
from app.boundaries.http.settlement import settlement_coordinator
from app.infrastructure.repositories.budget_repo import BudgetRepository
from app.infrastructure.repositories.fulfillment_repo import FulfillmentRepository
from app.infrastructure.repositories.quotation_repo import QuotationRepository

router = APIRouter(prefix="/api/v1/requests", tags=["内控证据"])


class ControlEvidenceOut(BaseModel):
    """顶层字段白名单；分区内部继续复用既有响应体口径。"""

    schema_version: str
    generated_at: datetime
    record: dict[str, Any] = Field(default_factory=dict)
    releases: list[dict[str, Any]] = Field(default_factory=list)


def evidence_coordinator(session: SessionDep) -> ControlEvidenceCoordinator:
    purchase = purchase_coordinator(session)
    return ControlEvidenceCoordinator(
        purchase=purchase,
        approval=approval_coordinator(session),
        settlement=settlement_coordinator(session),
        budgets=BudgetRepository(session),
        quotations=QuotationRepository(session),
        fulfillment=FulfillmentRepository(session),
    )


@router.get(
    "/{request_id}/control-evidence",
    response_model=ControlEvidenceOut,
    summary="单申请内控证据包（只读）",
    responses={404: {"description": "申请不存在，或不在当前用户的可见范围内"}},
)
async def control_evidence(
    request_id: uuid.UUID, user: CurrentUser, session: SessionDep
) -> ControlEvidenceOut:
    """基础可见范围先由申请详情判定；分区权限再按既有角色集合控制。"""
    body = await evidence_coordinator(session).evidence(
        request_id=request_id,
        actor_id=user.id,
        roles=user.roles,
        department_id=user.department_id,
    )
    return ControlEvidenceOut.model_validate(body)
