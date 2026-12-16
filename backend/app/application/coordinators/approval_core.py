"""ApprovalOpsCore：审批规划与动作两个 mixin 共享的属性声明。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from app.application.ports import (
    ApprovalRepositoryPort,
    BudgetLedgerPort,
    CatalogRepositoryPort,
    PurchaseRepositoryPort,
    RequestEventRepositoryPort,
    UnitOfWork,
    UserDirectoryPort,
)
from app.infrastructure.repositories.decision_repo import DecisionRepository

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


class ApprovalOpsCore:
    _approvals: ApprovalRepositoryPort
    _requests: PurchaseRepositoryPort
    _events: RequestEventRepositoryPort
    _users: UserDirectoryPort
    _catalog: CatalogRepositoryPort
    _uow: UnitOfWork
    _budgets: BudgetLedgerPort | None
    _clauses: Any | None
    _decisions: DecisionRepository | None
    _deviation_refresher: Callable[[Any], Awaitable[Any]] | None
    _department_scope: Callable[..., Any]
    _scope_for: Callable[..., Any]
    _refresh_deviation_projection: Callable[[Any], Awaitable[Any]]
