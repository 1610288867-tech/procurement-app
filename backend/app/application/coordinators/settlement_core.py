"""SettlementOpsCore：Mixin 共享的属性声明（类型与 __init__ 参数一致；仅类型检查用）。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.application.idempotency import IdempotencyCoordinator
from app.application.ports import UnitOfWork
from app.infrastructure.repositories.fulfillment_repo import FulfillmentRepository
from app.infrastructure.repositories.invoice_repo import InvoiceRepository


class SettlementOpsCore:
    _payments: Any
    _budgets: Any
    _invoices: InvoiceRepository
    _fulfillment: FulfillmentRepository
    _quotations: Any
    _requests: Any
    _catalog: Any
    _events: Any
    _idempotency: IdempotencyCoordinator
    _uow: UnitOfWork
    _scope_for: Callable[..., Any]
    _require_visible_request: Callable[..., Any]
    match_precheck: Callable[..., Any]

