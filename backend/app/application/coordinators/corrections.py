"""已付款错票的完整纠错链（plan3 阶段 1.1）。

一个请求只做一条链：

    全额退款 → 主单 PAID→INVOICED → 作废旧票 → 登记新票 → 建第二张付款单并付款

所有写操作留在同一个请求事务里，由幂等协调器最后统一提交；任一步失败都回滚。
事件仍按各自业务语义追加，历史付款与发票行不更新金额，只追加冲正/作废事实。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import date
from typing import Any

from app.application.coordinators.settlement_core import SettlementOpsCore
from app.application.coordinators.settlement_shared import (
    SCOPE_PAID_INVOICE_CORRECTION,
    payment_payload,
)
from app.domain.enums import PAYMENT_PAID, RequestStatus
from app.domain.events import (
    INVOICE_ADDED,
    INVOICE_VOIDED,
    PAYMENT_COMPLETED,
    PAYMENT_CREATED,
    REFUND_COMPLETED,
)
from app.domain.fulfillment import check_within_approved_amount
from app.domain.payment_refund import RefundError, plan_refund
from app.errors import BusinessError, ConflictError, NotFoundError


class CorrectionsOpsMixin(SettlementOpsCore):
    async def paid_invoice_correction_atomic(
        self,
        *,
        payment_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
        expected_request_version: int,
        supplier_id: uuid.UUID,
        invoice_no: str,
        amount_fen: int,
        tax_amount_fen: int,
        issued_on: date | None,
        attachment_id: uuid.UUID | None,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """发起一次已付款错票纠错；幂等键重放最终响应。"""

        async def work() -> dict[str, Any]:
            return await self._paid_invoice_correction_in_transaction(
                payment_id=payment_id,
                actor_id=actor_id,
                roles=roles,
                department_id=department_id,
                expected_request_version=expected_request_version,
                supplier_id=supplier_id,
                invoice_no=invoice_no,
                amount_fen=amount_fen,
                tax_amount_fen=tax_amount_fen,
                issued_on=issued_on,
                attachment_id=attachment_id,
            )

        result = await self._idempotency.run_atomic(
            actor_id=actor_id,
            scope=SCOPE_PAID_INVOICE_CORRECTION,
            key=idempotency_key,
            payload={
                "payment_id": str(payment_id),
                "request_version": expected_request_version,
                "supplier_id": str(supplier_id),
                "invoice_no": invoice_no,
                "amount_fen": int(amount_fen),
                "tax_amount_fen": int(tax_amount_fen),
                "issued_on": issued_on.isoformat() if issued_on else None,
                "attachment_id": str(attachment_id) if attachment_id else None,
            },
            work=work,
            dump=lambda value: value,
        )
        return result.value

    async def _paid_invoice_correction_in_transaction(
        self,
        *,
        payment_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
        expected_request_version: int,
        supplier_id: uuid.UUID,
        invoice_no: str,
        amount_fen: int,
        tax_amount_fen: int,
        issued_on: date | None,
        attachment_id: uuid.UUID | None,
    ) -> dict[str, Any]:
        payment = await self._payments.get(payment_id)
        if payment is None:
            raise NotFoundError(f"付款单不存在：{payment_id}")

        request = await self._requests.lock_request(
            payment.request_id,
            scope=await self._scope_for(
                actor_id=actor_id, roles=roles, department_id=department_id
            ),
            actor_id=actor_id,
        )
        if request is None:
            raise NotFoundError(f"采购申请不存在：{payment.request_id}")

        if request.status != RequestStatus.PAID.value:
            raise ConflictError(
                f"这张单子现在是 {request.status}，不能纠错"
                "（只有已付款且未归档（PAID）的申请可以）"
            )
        if int(request.version) != expected_request_version:
            raise ConflictError("版本已过期，或状态已被其他人改变，请刷新后重试")
        if payment.status != PAYMENT_PAID or int(payment.refunded_fen) != 0:
            raise BusinessError(
                "这张付款单已被部分或全额冲正，不能再次纠错"
                "（纠错只允许从一笔未冲正的 PAID 付款开始）",
                status_code=409,
                code="PAYMENT_REFUND_STATE_INVALID",
            )

        order = await self._fulfillment.order_of(payment.request_id)
        if order is None:  # pragma: no cover - 状态机保证 PAID 一定有订单
            raise ConflictError("这张单子找不到采购订单 —— 数据不一致，请人工核对")
        if supplier_id != order.supplier_id:
            raise BusinessError(
                "新票供应商与订单供应商不一致，不能纠错",
                status_code=422,
                code="INVOICE_SUPPLIER_MISMATCH",
            )
        if amount_fen <= 0:
            raise BusinessError(
                "新票金额必须大于 0", status_code=422, code="INVOICE_AMOUNT_INVALID"
            )
        if tax_amount_fen < 0 or tax_amount_fen > amount_fen:
            raise BusinessError(
                f"税额 {tax_amount_fen} 必须落在 0 到新票金额 {amount_fen} 之间",
                status_code=422,
                code="INVOICE_TAX_INVALID",
            )

        active_old_invoices = [
            record
            for record in await self._invoices.list_for_request(payment.request_id)
            if record.status == "ACTIVE"
        ]
        if not active_old_invoices:
            raise ConflictError("这张已付款申请没有有效旧票，不能执行错票纠错")

        # ① 全额退款。先抢冲正权，再动预算。
        try:
            refund_plan = plan_refund(
                paid_fen=int(payment.amount),
                refunded_before_fen=int(payment.refunded_fen),
                requested_fen=int(payment.amount),
            )
        except RefundError as exc:
            raise ConflictError(f"付款单的退款账不自洽：{exc}") from exc
        if not await self._payments.apply_refund(
            payment_id,
            amount_fen=refund_plan.requested_fen,
            refunded_before_fen=refund_plan.refunded_before_fen,
        ):
            raise ConflictError("这张付款单刚被其他人冲正，请刷新后重试")
        refund_record = await self._payments.add_refund(
            payment_id=payment_id,
            amount_fen=refund_plan.requested_fen,
            reason="已付款错票纠错全额退款",
            created_by=actor_id,
        )
        if request.budget_id is not None and not await self._budgets.refund(
            budget_id=request.budget_id,
            request_id=payment.request_id,
            amount_fen=refund_plan.requested_fen,
        ):
            raise ConflictError("预算已花金额不足，无法冲正纠错退款")
        await self._events.append(
            request_id=payment.request_id,
            event_type=REFUND_COMPLETED,
            actor_id=actor_id,
            from_status=RequestStatus.PAID.value,
            to_status=RequestStatus.PAID.value,
            payload={
                "payment_id": str(payment.id),
                "refund_id": str(refund_record.id),
                "amount_fen": refund_plan.requested_fen,
                "refunded_fen": refund_plan.refunded_after_fen,
                "is_full": True,
                "reason": "已付款错票纠错全额退款",
            },
        )

        # ② 主单显式回到可付款态；旧票随后作废，新票补登。
        invoiced_version = expected_request_version + 1
        if not await self._requests.transition_status(
            request_id=payment.request_id,
            expected_version=expected_request_version,
            from_status=RequestStatus.PAID.value,
            to_status=RequestStatus.INVOICED.value,
            extra={},
        ):
            raise ConflictError("状态已被其他人改变，纠错未执行")

        voided_ids: list[str] = []
        old_invoice_total = int((await self._invoices.totals_of(payment.request_id))[0])
        for invoice in active_old_invoices:
            if not await self._invoices.mark_voided(invoice.id):
                raise ConflictError("旧票状态已被其他人改变，纠错未执行")
            voided_ids.append(str(invoice.id))
            await self._events.append(
                request_id=payment.request_id,
                event_type=INVOICE_VOIDED,
                actor_id=actor_id,
                from_status=RequestStatus.INVOICED.value,
                to_status=RequestStatus.INVOICED.value,
                payload={
                    "invoice_id": str(invoice.id),
                    "invoice_no": invoice.invoice_no,
                    "amount_fen": int(invoice.amount),
                    "reason": "已付款错票纠错",
                    "invoice_total_fen": old_invoice_total,
                    "invoice_count": len(active_old_invoices),
                },
            )

        # ②.5 新票与正常登记走**同一道申请金额闸**：纠错换票不该成为
        # "实付超过审批金额"的旁路 —— 三单匹配的容差允许发票高于订单，
        # 订单顶格时高出的部分付款时必然被拒（与登记发票同一纯函数、同一错误码）。
        # 作废旧票已在上面 mark_voided，totals_of 只含剩余有效票。
        active_total_after_void, _void_count = await self._invoices.totals_of(
            payment.request_id
        )
        invoice_problem = check_within_approved_amount(
            proposed_amount_fen=active_total_after_void + amount_fen,
            request_amount_fen=int(request.amount_total),
            stage="发票",
        )
        if invoice_problem:
            raise BusinessError(
                invoice_problem, status_code=422, code="INVOICE_OVER_REQUEST_AMOUNT"
            )

        replacement = await self._invoices.create(
            request_id=payment.request_id,
            supplier_id=supplier_id,
            invoice_no=invoice_no,
            amount_fen=amount_fen,
            tax_amount_fen=tax_amount_fen,
            issued_on=issued_on,
            attachment_id=attachment_id,
            created_by=actor_id,
        )
        invoice_total, invoice_count = await self._invoices.totals_of(payment.request_id)
        await self._events.append(
            request_id=payment.request_id,
            event_type=INVOICE_ADDED,
            actor_id=actor_id,
            from_status=RequestStatus.INVOICED.value,
            to_status=RequestStatus.INVOICED.value,
            payload={
                "invoice_id": str(replacement.id),
                "invoice_no": replacement.invoice_no,
                "supplier_id": str(replacement.supplier_id),
                "amount_fen": int(replacement.amount),
                "tax_amount_fen": int(replacement.tax_amount),
                "invoice_total_fen": invoice_total,
                "invoice_count": invoice_count,
                "attachment_id": str(attachment_id) if attachment_id else None,
            },
        )

        # ③ 建第二张付款单。REFUNDED 已不占用部分唯一索引，attempt_no 继续递增。
        attempt_no = await self._payments.next_attempt_no(payment.request_id)
        second_payment = await self._payments.create(
            request_id=payment.request_id,
            amount_fen=invoice_total,
            created_by=actor_id,
            attempt_no=attempt_no,
        )
        await self._events.append(
            request_id=payment.request_id,
            event_type=PAYMENT_CREATED,
            actor_id=actor_id,
            from_status=RequestStatus.INVOICED.value,
            to_status=RequestStatus.INVOICED.value,
            payload={
                "payment_id": str(second_payment.id),
                "amount_fen": invoice_total,
                "invoice_count": invoice_count,
                "attempt_no": int(second_payment.attempt_no),
            },
        )

        # ④ 第二次付款仍过三单匹配；任一检查失败时整链随请求事务回滚。
        precheck = await self.match_precheck(
            request_id=payment.request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )
        if not precheck["passed"]:
            raise BusinessError(
                "新票三单匹配未通过："
                + "；".join(issue["message"] for issue in precheck["issues"]),
                status_code=422,
                code="MATCH_FAILED",
            )
        if int(second_payment.amount) != int(precheck["invoice_total_fen"]):
            raise ConflictError("新票付款金额与有效发票合计不一致，纠错未执行")
        if not await self._payments.mark_paid(second_payment.id):
            raise ConflictError("第二张付款单已被其他人处理，纠错未执行")
        released_fen = 0
        # ① 已退整笔旧票款（spent 不再含 P），这里按**新票绝对额**入账使 spent 终态 = N；
        # 不能按差额 N−P 调整：等额票会把 spent 清零，小额票的守卫 spent ≥ P−N 永不成立。
        if (
            request.budget_id is not None
            and not await self._budgets.corrected_spend(
                budget_id=request.budget_id,
                request_id=payment.request_id,
                amount_fen=int(second_payment.amount),
            )
        ):
            raise ConflictError("预算可用额度不足，无法记入纠错后的新票金额")
        if not await self._requests.transition_status(
            request_id=payment.request_id,
            expected_version=invoiced_version,
            from_status=RequestStatus.INVOICED.value,
            to_status=RequestStatus.PAID.value,
            extra={},
        ):
            raise ConflictError("状态已被其他人改变，第二次付款未执行")
        await self._events.append(
            request_id=payment.request_id,
            event_type=PAYMENT_COMPLETED,
            actor_id=actor_id,
            from_status=RequestStatus.INVOICED.value,
            to_status=RequestStatus.PAID.value,
            payload={
                "payment_id": str(second_payment.id),
                "amount_fen": int(second_payment.amount),
                "released_fen": released_fen,
                "invoice_total_fen": invoice_total,
                "order_amount_fen": int(order.amount),
                "attempt_no": int(second_payment.attempt_no),
                "correction": True,
            },
        )

        reloaded_payment = await self._payments.get(
            second_payment.id, populate_existing=True
        )
        reloaded_request = await self._requests.get_request(
            payment.request_id,
            scope=await self._scope_for(
                actor_id=actor_id, roles=roles, department_id=department_id
            ),
            actor_id=actor_id,
            populate_existing=True,
        )
        assert reloaded_payment is not None and reloaded_request is not None  # noqa: S101
        return {
            "old_payment": payment_payload(
                await self._payments.get(payment_id, populate_existing=True)
            ),
            "new_payment": payment_payload(reloaded_payment),
            "refund_amount_fen": refund_plan.requested_fen,
            "voided_invoice_ids": voided_ids,
            "replacement_invoice_id": str(replacement.id),
            "second_payment_amount_fen": int(reloaded_payment.amount),
            "request_status": reloaded_request.status,
            "request_version": reloaded_request.version,
            "request_id": str(reloaded_request.id),
        }
