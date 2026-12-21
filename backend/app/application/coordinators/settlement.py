"""发票与三单匹配的用例（M10 / 8.3）。

============================ 两个用例，两种性质 ============================
**登记发票**（`add_invoice`）是**写**：

    ① 申请在 `RECEIVED`（还没收货就不能收票 —— 状态机也只允许 `RECEIVED → INVOICED`）
    ② 发票供应商 = 订单供应商（收一张别家的票没有意义，登记下来只会让匹配必然失败）
    ③ 发票号在**同一张申请内**不重复（重复录入要让人看见，不能静默换号）
    ④ 条件更新推主单 `RECEIVED → INVOICED` + 写事件 + 提交

**三单匹配预检**（`match_precheck`）是**纯读**：

    它**不做任何状态变更**（实施计划 2431 行明确写了）。
    真正的拦截点在"执行付款"那一刻（8.4）—— 那是唯一真正动钱、
    也是唯一能保证"校验通过后没有再改单据"的时机。
    预检只是给前端渲染三列对比页用的。

============================ 为什么发票可以做多张 ============================
一笔申请只允许**一张**订单、**一次**收货，但发票可以**多张**：
现实里分批开票很常见，而拆单不常见。所以匹配时发票金额**求和**
（订单级粒度，实施计划 2420 行）。

这带来一个容易写错的地方：**多张发票的供应商一致性要"全部一致"**，
不是"看第一张"（领域设计 1372 行专门点了名）。判定在
`domain/settlement_policy.document_supplier_consistent` 里，只有一处实现。

============================ 为什么登记发票时就把"供应商不对"挡掉 ============================
三单匹配里本来就有这条规则，为什么还要在登记时挡一次？

    因为登记时挡掉**能给出更好的错误**（"这张票的供应商不是订单供应商"），
    而留到付款时才炸，用户已经以为票登记好了 —— 到付款那一刻才发现对不上，
    中间隔了几天，`created_by` 那个人的上下文也没了。

挡在入口 + 匹配时再判一次，两层不冲突：入口是为了体验，匹配是为了**动钱之前**必然检查。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from app.application.coordinators.corrections import CorrectionsOpsMixin
from app.application.coordinators.invoices import InvoicesOpsMixin
from app.application.coordinators.payments import PaymentsOpsMixin
from app.application.coordinators.refunds import RefundsOpsMixin
from app.application.coordinators.settlement_shared import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    invoice_payload,
    refund_payload,
)
from app.application.coordinators.settlement_shared import (
    payment_payload as payment_payload,
)
from app.application.idempotency import IdempotencyCoordinator
from app.application.ports import UnitOfWork
from app.domain.enums import RequestStatus
from app.domain.events import (
    REQUEST_CLOSED,
)
from app.domain.permissions import needs_department_subtree, resolve_request_scope
from app.domain.settlement_policy import (
    document_supplier_consistent,
    precheck_three_way,
)
from app.errors import ConflictError, NotFoundError
from app.infrastructure.repositories.fulfillment_repo import FulfillmentRepository
from app.infrastructure.repositories.invoice_repo import InvoiceRepository


def build_settlement_coordinator(
    session: Any, *, claim_session_factory: Any
) -> SettlementCoordinator:
    """按一次请求的会话装配发票 / 匹配 / 付款用例的依赖。

    与 `build_sourcing_coordinator` / `build_fulfillment_coordinator` 同一个理由：
    装配只写一份，边界层与测试共用。**没有配置参数** —— 容差是业务常量
    （`domain/settlement_policy`），不是制度参数，所以不需要配置项
    （与比价线不同：那条线各公司差别很大，2% 与 50 元是行业惯例）。
    """
    from app.infrastructure.repositories.budget_repo import BudgetRepository
    from app.infrastructure.repositories.catalog_repo import CatalogRepository
    from app.infrastructure.repositories.event_repo import RequestEventRepository
    from app.infrastructure.repositories.payment_repo import PaymentRepository
    from app.infrastructure.repositories.purchase_repo import PurchaseRepository
    from app.infrastructure.repositories.quotation_repo import QuotationRepository

    return SettlementCoordinator(
        invoices=InvoiceRepository(session),
        payments=PaymentRepository(session),
        budgets=BudgetRepository(session),
        fulfillment=FulfillmentRepository(session),
        quotations=QuotationRepository(session),
        requests=PurchaseRepository(session),
        catalog=CatalogRepository(session),
        events=RequestEventRepository(session),
        idempotency=IdempotencyCoordinator(
            claim_session_factory=claim_session_factory, session=session
        ),
        uow=session,
    )


class SettlementCoordinator(
    InvoicesOpsMixin, PaymentsOpsMixin, RefundsOpsMixin, CorrectionsOpsMixin
):
    def __init__(
        self,
        *,
        invoices: InvoiceRepository,
        payments: Any,  # PaymentRepository（8.4）
        budgets: Any,  # BudgetRepository：settle() 里那条"差额必须显式释放"
        fulfillment: FulfillmentRepository,
        quotations: Any,  # QuotationRepositoryPort：只为"有没有定标"这类一致性检查留位置
        requests: Any,  # PurchaseRepositoryPort
        catalog: Any,  # CatalogRepositoryPort：算部门树
        events: Any,  # RequestEventRepositoryPort
        idempotency: IdempotencyCoordinator,
        uow: UnitOfWork,
    ) -> None:
        self._payments = payments
        self._budgets = budgets
        self._invoices = invoices
        self._fulfillment = fulfillment
        self._quotations = quotations
        self._requests = requests
        self._catalog = catalog
        self._events = events
        self._idempotency = idempotency
        self._uow = uow

    # ------------------------------------------------------------------ 可见范围

    async def _scope_for(
        self, *, actor_id: uuid.UUID, roles: Sequence[str], department_id: uuid.UUID | None
    ) -> Any:
        """与询价、订单、收货**同一套**可见范围判定（判据只有一处实现）。"""
        from app.domain.org import descendant_ids, parent_map

        if department_id is None or not needs_department_subtree(
            roles, department_id=department_id
        ):
            return resolve_request_scope(
                roles, actor_id=actor_id, department_id=department_id
            )
        departments = await self._catalog.list_departments(only_active=False)
        parents = parent_map((row.id, row.parent_id) for row in departments)
        return resolve_request_scope(
            roles,
            actor_id=actor_id,
            department_id=department_id,
            sub_department_ids=descendant_ids(department_id, parents),
        )

    async def _require_visible_request(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
    ) -> Any:
        request = await self._requests.get_request(
            request_id,
            scope=await self._scope_for(
                actor_id=actor_id, roles=roles, department_id=department_id
            ),
            actor_id=actor_id,
        )
        if request is None:
            raise NotFoundError(f"采购申请不存在：{request_id}")
        return request

    # ------------------------------------------------------------------ 待付款队列

    async def list_payment_queue(
        self,
        *,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
        limit: int = DEFAULT_PAGE_SIZE,
        offset: int = 0,
    ) -> tuple[Sequence[Any], int]:
        """待付款队列：状态为 `INVOICED` 的单子（收过货、有发票、等着付）。

        `INVOICED` 的含义是"**可以进入付款流程**"，不是"付款条件已全部满足" ——
        三单匹配还没跑（它跑在"执行付款"那一刻，8.4）。
        所以这个队列是"待办清单"，不是"可以付款的清单"。
        """
        return await self._requests.list_requests(
            scope=await self._scope_for(
                actor_id=actor_id, roles=roles, department_id=department_id
            ),
            actor_id=actor_id,
            status=RequestStatus.INVOICED.value,
            limit=max(1, min(limit, MAX_PAGE_SIZE)),
            offset=max(0, offset),
        )

    # ------------------------------------------------------------------ 登记发票

    async def match_precheck(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
    ) -> dict[str, Any]:
        """三单匹配预检：**只读**，返回三列数据 + 问题列表。

        只读是刻意的（实施计划 2431 行）：它给前端渲染对比页，
        **不做任何状态变更**，也不把"匹配过"记到任何列上。
        真拦截在"执行付款"（8.4）—— 那是唯一真正动钱的时刻。
        """
        request = await self._require_visible_request(
            request_id=request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )

        order = await self._fulfillment.order_of(request_id)
        ordered_qty: int | None = None
        ordered_amount_fen: int | None = None
        order_supplier_id: str | None = None
        order_line_count = 0
        if order is not None:
            ordered_qty = await self._fulfillment.ordered_quantity_of(order.id)
            ordered_amount_fen = int(order.amount)
            order_supplier_id = str(order.supplier_id)
            order_line_count = len(await self._fulfillment.order_lines(order.id))

        accepted_qty = await self._fulfillment.accepted_quantity_of(request_id)
        receipt = await self._fulfillment.receipt_of(request_id)
        invoices = await self._invoices.list_for_request(request_id)
        invoice_amount_fen, invoice_count = await self._invoices.totals_of(request_id)
        supplier_ids = await self._invoices.supplier_ids_of(request_id)

        # 多张发票的一致性：**全部一致**才算一致（不是看第一张）
        all_suppliers_match = document_supplier_consistent(
            order_supplier_id=order_supplier_id or "",
            supplier_ids=supplier_ids,
        )

        issues = precheck_three_way(
            ordered_qty=ordered_qty,
            ordered_amount_fen=ordered_amount_fen,
            order_supplier_id=order_supplier_id,
            accepted_qty=accepted_qty,
            receipt_exists=receipt is not None,
            invoice_amount_fen=invoice_amount_fen,
            invoice_count=invoice_count,
            all_suppliers_match=all_suppliers_match,
        )
        return {
            "request": {
                "id": str(request.id),
                "code": request.code,
                "title": request.title,
                "status": request.status,
                "version": request.version,
                "request_amount_fen": int(request.amount_total),
            },
            "order": (
                {
                    "id": str(order.id),
                    "order_no": order.order_no,
                    "supplier_id": str(order.supplier_id),
                    "amount_fen": int(order.amount),
                    "ordered_qty": ordered_qty,
                    "line_count": order_line_count,
                }
                if order is not None
                else None
            ),
            "receipt": {
                # `accepted_qty` 是**所有收货明细求和**（订单级粒度）
                "accepted_qty": accepted_qty,
                # 有没有收货单：`accepted_qty` 为 0 可能是"没有收货单"，
                # 也可能是"收过货但一件都没合格"—— 界面上这两者要能分开看
                "receipt_exists": receipt is not None,
                "receipt_id": str(receipt.id) if receipt is not None else None,
            },
            "invoices": [invoice_payload(record) for record in invoices],
            "invoice_total_fen": invoice_amount_fen,
            "invoice_count": invoice_count,
            "all_suppliers_match": all_suppliers_match,
            "passed": not issues,
            "issues": [
                {
                    "code": issue.code,
                    "message": issue.message,
                    "expected": issue.expected,
                    "actual": issue.actual,
                }
                for issue in issues
            ],
        }

    # ================================================================ 付款与归档（8.4）

    async def close(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
        expected_version: int,
    ) -> dict[str, Any]:
        """归档（`PAID → CLOSED`，**终态**）。

        归档之后这张单子不再出现在任何待办队列里（所有队列按状态过滤），
        但它仍然是可查的 —— 归档是"这件事办完了"，不是删除。

        为什么要有这一步而不是"付完就自动归档"：
        付款之后可能还有发票原件归档、合同盖章这类线下动作，
        自动归档会把"钱付了"和"事办完了"混成同一个时刻。
        """
        request = await self._require_visible_request(
            request_id=request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )
        if request.status != RequestStatus.PAID.value:
            raise ConflictError(
                f"这张单子现在是 {request.status}，不能归档（只有已付款（PAID）的申请可以）"
            )

        moved = await self._requests.transition_status(
            request_id=request_id,
            expected_version=expected_version,
            from_status=RequestStatus.PAID.value,
            to_status=RequestStatus.CLOSED.value,
            # 归档是这张单子真正的「关闭时刻」：closed_at 在这里写真实时间。
            # （审批通过进 SOURCING 不写；驳回/撤回/丢弃在各自入口写。）
            extra={"closed_at": datetime.now(UTC)},
        )
        if not moved:
            raise ConflictError("版本已过期，或状态已被其他人改变，请刷新后重试")

        await self._events.append(
            request_id=request_id,
            event_type=REQUEST_CLOSED,
            actor_id=actor_id,
            from_status=RequestStatus.PAID.value,
            to_status=RequestStatus.CLOSED.value,
            payload={},
        )
        await self._uow.commit()

        reloaded = await self._requests.get_request(
            request_id,
            scope=await self._scope_for(
                actor_id=actor_id, roles=roles, department_id=department_id
            ),
            actor_id=actor_id,
            populate_existing=True,
        )
        return {
            "request_id": str(reloaded.id),
            "status": reloaded.status,
            "version": reloaded.version,
        }

    # ------------------------------------------------------------------ 读付款单

    async def list_payments(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
    ) -> list[Any]:
        """这张申请的**全部**付款单（含 `FAILED` 的尝试）。

        含失败的：界面要能说"这是第 2 次尝试" ——
        只显示成功那张，会让"付了三次才成功"看起来像"只付过一次"。
        """
        await self._require_visible_request(
            request_id=request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )
        return await self._payments.list_for_request(request_id)

    async def list_refunds(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
    ) -> list[dict[str, Any]]:
        """某申请的退款明细（跟随付款可见范围），只读给证据包使用。"""
        payments = await self.list_payments(
            request_id=request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )
        refunds: list[dict[str, Any]] = []
        for payment in payments:
            for refund in await self._payments.list_refunds(payment.id):
                refunds.append(refund_payload(refund, payment_id=payment.id))
        return refunds

    async def get_payment(
        self,
        *,
        payment_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
    ) -> Any:
        payment = await self._payments.get(payment_id)
        if payment is None:
            raise NotFoundError(f"付款单不存在：{payment_id}")
        await self._require_visible_request(
            request_id=payment.request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )
        return payment


# ------------------------------------------------------------------ 响应体构造

__all__ = [
    "SettlementCoordinator",
    "build_settlement_coordinator",
    "invoice_payload",
    "payment_payload",
    "refund_payload",
]
