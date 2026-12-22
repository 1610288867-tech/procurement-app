"""PurchaseOpsCore：Mixin 共享的属性声明（类型与 __init__ 参数一致；仅类型检查用）。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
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

#: 幂等 scope：**端点标识**，写死在这里。
#: 同一把 key 在"提交"和"撤回"之间必须互不干扰 —— scope 混了的话，
#: 撤回请求会拿到提交请求的响应，而且看起来一切正常。
SCOPE_SUBMIT = "POST:/api/v1/requests/{id}/submit"
SCOPE_WITHDRAW = "POST:/api/v1/requests/{id}/withdraw"
#: 终止（口径⑤，2026-12-21）：采购发起与财务确认是两个独立端点、两把幂等键。
SCOPE_TERMINATE_REQUEST = "POST:/api/v1/requests/{id}/termination"
SCOPE_TERMINATE_CONFIRM = "POST:/api/v1/requests/{id}/termination/confirm"
#: 确认 Agent 提案后真正建草稿。scope 按项目约定写成 `METHOD:/path`。
#: 幂等键是**确认令牌**（由"谁 + 什么内容"算出，天然唯一）。
SCOPE_CREATE_DRAFT = "POST:/api/v1/chat/confirm-draft"

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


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
    _require_own_draft: Callable[..., Any]
    _reload: Callable[..., Any]
    _do_transition: Callable[..., Any]
    _require_visible_and_owned: Callable[..., Any]
    _validate_submission: Callable[..., Any]
    _claim_budget: Callable[..., Any]


def _now() -> datetime:
    return datetime.now(UTC)
