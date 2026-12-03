"""PurchaseOpsCore：Mixin 共享的属性声明（类型与 __init__ 参数一致；仅类型检查用）。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.application.coordinators.approval import ApprovalCoordinator
from app.application.idempotency import IdempotencyCoordinator
from app.application.ports import (
    AttachmentRepositoryPort,
    BudgetLedgerPort,
    CatalogRepositoryPort,
    ObjectStorePort,
    PurchaseRepositoryPort,
    RequestEventRepositoryPort,
    UnitOfWork,
)
from app.domain.attachments import (
    ImageDecoder,
)


class PurchaseOpsCore:
    _requests: PurchaseRepositoryPort
    _events: RequestEventRepositoryPort
    _catalog: CatalogRepositoryPort
    _idempotency: IdempotencyCoordinator
    _uow: UnitOfWork
    _budgets: BudgetLedgerPort | None
    _approval: ApprovalCoordinator | None
    _attachments: AttachmentRepositoryPort | None
    _objects: ObjectStorePort | None
    _image_decoder: ImageDecoder | None
    _new_session: Callable[[], Any] | None
    _scope_for: Callable[..., Any]
