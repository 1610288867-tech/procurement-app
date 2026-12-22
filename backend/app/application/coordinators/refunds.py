"""退款：事务内退款与原子退款（原 settlement.py 逐字迁入，2026-12-02 拆分）。"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from app.application.coordinators.settlement_core import SettlementOpsCore
from app.application.coordinators.settlement_shared import (
    SCOPE_REFUND,
    payment_payload,
)
from app.domain.enums import PAYMENT_PAID, RequestStatus
from app.domain.events import (
    REFUND_COMPLETED,
)
from app.domain.payment_refund import (
    CODE_STATE_BROKEN,
    RefundError,
    plan_refund,
)
from app.errors import BusinessError, ConflictError, NotFoundError


class RefundsOpsMixin(SettlementOpsCore):
    async def _refund_in_transaction(
        self,
        *,
        payment_id: uuid.UUID,
        amount_fen: int,
        reason: str | None,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
    ) -> dict[str, Any]:
        """退款冲正：**钱退回一部分或全部，但这张单子发生过的事实不变**。

        顺序与 `pay()` 同一个道理，**先抢权再动账**：

            ① 付款单存在 + 主单在可见范围内
            ② 状态必须是 `PAID`（`PENDING` 没得退；`REFUNDED` 已退满）
            ③ 纯函数 `plan_refund` 算"可退多少、退完是什么状态"（422 的判据）
            ④ **条件更新** `refunded_fen`（乐观锁 + `<= amount` 守卫），输 → 409
            ⑤ 写一行 `payment_refunds`（账本要能回答"哪几笔、为什么"）
            ⑥ 预算冲正：`amount_spent -= 本次退款`，写 `REFUND` 流水
            ⑦ 事件 `REFUND_COMPLETED`（状态不变）
            ⑧ 由原子幂等包装把业务结果与 `COMPLETED` 一次提交

        **为什么状态要等"退满"才进 `REFUNDED`**：部分退款之后这张单子仍是已付款，
        只是钱少了一部分。把第一次部分退款就标成 `REFUNDED`，
        会让"还能不能再退"这件事失去依据，也会让报表把部分退当成全退。

        **为什么退款额要减 `amount_spent` 而不是加 `amount_reserved`**：
        结算是 `预留 → 已花`，钱真的离开了预算；退回来是"已花 → 可用"。
        退回预留等于假装这笔钱还没付过，那会让"本月已花"虚低。
        """
        payment = await self._payments.get(payment_id)
        if payment is None:
            raise NotFoundError(f"付款单不存在：{payment_id}")

        # **锁主单再判状态**：退款与并发归档之间是"先查再写"竞态 ——
        # 不锁的话，这里读到 PAID、归档先提交，退款就落在一张已终态的单子上。
        # 付款、发票作废、错票纠错拿的都是同一把锁，口径一致。
        request = await self._requests.lock_request(
            payment.request_id,
            scope=await self._scope_for(
                actor_id=actor_id, roles=roles, department_id=department_id
            ),
            actor_id=actor_id,
        )
        if request is None:
            raise NotFoundError(f"采购申请不存在：{payment.request_id}")
        if request.status == RequestStatus.CLOSED.value:
            raise ConflictError(
                "这张单子已归档（终态），不能再退款"
                "（归档后付款、退款、改动都不允许；退款要在归档前处理）"
            )
        if payment.status != PAYMENT_PAID:
            raise ConflictError(
                f"这张付款单现在是 {payment.status}，不能退款"
                "（只有已付款（PAID）的付款单可以退；退满后状态是 REFUNDED）"
            )

        try:
            plan = plan_refund(
                paid_fen=int(payment.amount),
                refunded_before_fen=int(payment.refunded_fen),
                requested_fen=amount_fen,
            )
        except RefundError as exc:
            if exc.code == CODE_STATE_BROKEN:
                # 账已经自相矛盾（已退 > 实付、或负数）：这不是调用方的错，
                # 但也不能继续算下去 —— 继续算只会把错误放大
                raise ConflictError(f"付款单的退款账不自洽：{exc}") from exc
            raise BusinessError(str(exc), status_code=422, code=exc.code) from exc

        if not await self._payments.apply_refund(
            payment_id,
            amount_fen=plan.requested_fen,
            refunded_before_fen=plan.refunded_before_fen,
        ):
            raise ConflictError("这张付款单的退款已被其他人处理，或可退余额不足，请刷新后重试")

        refund_record = await self._payments.add_refund(
            payment_id=payment_id,
            amount_fen=plan.requested_fen,
            reason=reason,
            created_by=actor_id,
        )

        budget_id = request.budget_id
        # 与 `pay()` 同一口径：M7 之前的历史单据没有预留，也就不走预算。
        if budget_id is not None and not await self._budgets.refund(
            budget_id=budget_id,
            request_id=payment.request_id,
            amount_fen=plan.requested_fen,
        ):
            raise ConflictError(
                "预算已花金额不足，无法冲正（付款账与预算账可能不一致），请核对后重试"
            )

        await self._events.append(
            request_id=payment.request_id,
            event_type=REFUND_COMPLETED,
            actor_id=actor_id,
            # 主单状态不变：退款是钱的回转，不是流程的回退
            from_status=request.status,
            to_status=request.status,
            payload={
                "payment_id": str(payment.id),
                "refund_id": str(refund_record.id),
                "amount_fen": plan.requested_fen,
                "refunded_fen": plan.refunded_after_fen,
                "is_full": plan.is_full,
                "reason": reason,
            },
        )
        reloaded = await self._payments.get(payment_id, populate_existing=True)
        assert reloaded is not None  # 刚更新过
        return {
            "payment": payment_payload(reloaded),
            "refund_id": str(refund_record.id),
            "amount_fen": plan.requested_fen,
            "refunded_fen": plan.refunded_after_fen,
            "refundable_fen": plan.remaining_after_fen,
            "request_status": request.status,
            "request_version": request.version,
        }

    async def refund_atomic(
        self,
        *,
        payment_id: uuid.UUID,
        amount_fen: int,
        reason: str | None,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """请求级幂等退款：业务写与 `COMPLETED` 在同一事务提交。"""
        normalized_reason = (reason or "").strip() or None

        async def work() -> dict[str, Any]:
            return await self._refund_in_transaction(
                payment_id=payment_id,
                amount_fen=amount_fen,
                reason=normalized_reason,
                actor_id=actor_id,
                roles=roles,
                department_id=department_id,
            )

        result = await self._idempotency.run_atomic(
            actor_id=actor_id,
            scope=SCOPE_REFUND,
            key=idempotency_key,
            payload={
                "payment_id": str(payment_id),
                "amount_fen": amount_fen,
                "reason": normalized_reason,
            },
            work=work,
            dump=lambda value: value,
        )
        return result.value

    # ------------------------------------------------------------------ 归档

