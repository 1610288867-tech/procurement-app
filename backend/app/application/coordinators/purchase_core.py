"""PurchaseOpsCore：Mixin 共享的属性声明与小工具（类型与 __init__ 参数一致）。"""

from __future__ import annotations

import uuid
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
    QuotationRepositoryPort,
    RequestEventRepositoryPort,
    UnitOfWork,
)
from app.domain.attachments import (
    ImageDecoder,
)
from app.domain.events import termination_pending
from app.errors import BusinessError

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
    _quotations: QuotationRepositoryPort | None
    _new_session: Callable[[], Any] | None
    _scope_for: Callable[..., Any]
    _require_own_draft: Callable[..., Any]
    _reload: Callable[..., Any]
    _do_transition: Callable[..., Any]
    _require_visible_and_owned: Callable[..., Any]
    _validate_submission: Callable[..., Any]
    _claim_budget: Callable[..., Any]

    async def quotation_attachment_ids(self, request_id: uuid.UUID) -> list[Any]:
        """这张申请上被**任一状态**报价行引用的附件 id（口径①的判据数据）。

        只负责取数，**判定在 `domain.attachments.is_quotation_attachment`** ——
        附件列表、下载、时间线三处共用同一个纯函数，这里不重复实现规则。
        比价仓库未装配时返回空：此时过滤退化为仅按附件 kind 判定
        （生产装配总是注入仓库；退化为窄判定不会把非报价附件误藏）。

        放在核心而不是附件 mixin：时间线（purchase_requests mixin）与
        证据包协调者（持 `_purchase`）都要调它 —— mypy 按单个 mixin
        检查属性，放这里两个 mixin 与外部调用方都能看到同一个定义。
        """
        if self._quotations is None:
            return []
        rows = await self._quotations.list_for_request(request_id)
        return [row.attachment_id for row in rows if row.attachment_id is not None]


def _now() -> datetime:
    return datetime.now(UTC)


async def require_no_pending_termination(
    events: RequestEventRepositoryPort, request_id: Any, *, action: str
) -> None:
    """D1（2026-12-22 拍板）：挂起中的终止意愿冻结后续商业动作 → 409。

    判据唯一来源是 `domain.events.termination_pending`（发起事件存在即挂起；
    `TERMINATED` 是终态、走不到这些入口）。调用方必须在**锁后**调用 ——
    与状态闸同一形状：先 `lock_request`，再判状态，再判终止意愿。
    """
    timeline = await events.list_for_request(request_id)
    if termination_pending(event.event_type for event in timeline):
        raise BusinessError(
            f"这张申请已发起终止（待财务确认），不能{action}；"
            "等财务确认或拒绝后再继续",
            status_code=409,
            code="TERMINATION_PENDING",
        )
