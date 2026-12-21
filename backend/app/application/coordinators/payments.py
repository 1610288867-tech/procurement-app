"""付款：创建 / 支付 / 失败标记与队列（原 settlement.py 逐字迁入，2026-12-02 拆分）。"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy.exc import IntegrityError

from app.application.coordinators.settlement_core import SettlementOpsCore
from app.application.coordinators.settlement_shared import (
    SCOPE_CREATE_PAYMENT,
    SCOPE_PAY,
    payment_payload,
)
from app.domain.budget_policy import BudgetError
from app.domain.enums import RequestStatus
from app.domain.events import (
    INVOICE_MATCH_FAILED,
    PAYMENT_COMPLETED,
    PAYMENT_CREATED,
    PAYMENT_FAILED,
)
from app.errors import BusinessError, ConflictError, NotFoundError


class PaymentsOpsMixin(SettlementOpsCore):
    async def create_payment_idempotent(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """带幂等的创建付款单（H-006：业务与幂等完成同一次提交）。

        `work()` **不得自行 commit**：`create_payment(commit=False)` 只写不提交，
        由 `run_atomic` 回填 `COMPLETED` 之后统一提交。这样进程死在
        “业务已提交、幂等未完成”之间时，不会留下可被重试放大的窗口。
        """

        async def work() -> dict[str, Any]:
            return await self.create_payment(
                request_id=request_id,
                actor_id=actor_id,
                roles=roles,
                department_id=department_id,
                commit=False,
            )

        result = await self._idempotency.run_atomic(
            actor_id=actor_id,
            scope=SCOPE_CREATE_PAYMENT,
            key=idempotency_key,
            payload={"request_id": str(request_id)},
            work=work,
            dump=lambda value: value,
        )
        return result.value

    async def create_payment(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
        commit: bool = True,
    ) -> dict[str, Any]:
        """创建付款单（`PENDING`）。

        `commit=False` 只给幂等原子路径用（H-006）：写入停在 flush，
        由 `IdempotencyCoordinator.run_atomic` 与 `COMPLETED` 一次提交。
        默认 `True`，既有调用方与直连用例行为不变。

        ============================ 这里**只**做两件事 ============================
        实施计划 2429 行：创建付款单时**只校验"主单已收票（INVOICED）、且至少有一张有效发票"**。

        **不在这里跑三单匹配**：匹配跑在"执行付款"那一刻（2433 行）——
        那是唯一真正动钱、也是唯一能保证"校验通过后没有再改单据"的时机。
        在这里跑一遍的话，用户看到"匹配通过"就会以为可以付了，
        而中间发票可能被作废、金额可能被改。

        金额取**有效发票之和**（订单级粒度）：它可能不等于订单金额 ——
        容差之内就算匹配通过，差额由 M7 的"实付小于预留则显式释放"处理。
        """
        request = await self._require_visible_request(
            request_id=request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )
        if request.status != RequestStatus.INVOICED.value:
            raise ConflictError(
                f"这张单子现在是 {request.status}，不能创建付款单"
                "（只有已收票（INVOICED）的申请可以；没收货、没收票都不能付）"
            )

        amount_fen, invoice_count = await self._invoices.totals_of(request_id)
        if invoice_count == 0:
            # 状态是 INVOICED 却一张有效发票都没有 = 票全被作废了。
            # 这里给一句人话，而不是让付款单带着 0 元建出来（数据库 CHECK 也会拦，
            # 但那时用户看到的是一句数据库错误）。
            raise BusinessError(
                "这张申请没有有效发票（已登记的可能都被作废了），不能创建付款单",
                status_code=422,
                code="NO_ACTIVE_INVOICE",
            )

        existing = await self._payments.active_of(request_id)
        if existing is not None:
            # 已经有一张有效付款单（`uq_payment_active` 也会拦，但这里给一句人话）
            raise ConflictError(
                f"这张申请已经有一张付款单了（{existing.status}），不能重复创建"
                "（付款失败的尝试会保留痕迹，重新发起时请走同一张单子或先由财务处理）"
            )

        created = await self._create_payment_with_retry(
            request_id=request_id, amount_fen=amount_fen, actor_id=actor_id
        )
        # 撞号重试路径里 rollback() 会把会话中的对象**全部置为过期**；
        # 过期后再读 `request.status/version` 会触发异步惰性刷新 →
        # MissingGreenlet → 503。从库里强制重取一份再读
        #（populate_existing 覆盖身份映射里的旧对象）。
        request = await self._requests.get_request(
            request_id,
            scope=await self._scope_for(
                actor_id=actor_id, roles=roles, department_id=department_id
            ),
            actor_id=actor_id,
            populate_existing=True,
        )
        if request is None:  # pragma: no cover - 上面刚写过事件，主单不可能消失
            raise NotFoundError(f"采购申请不存在：{request_id}")

        await self._events.append(
            request_id=request_id,
            event_type=PAYMENT_CREATED,
            actor_id=actor_id,
            # 状态不变：钱还没动，主单仍是 INVOICED
            from_status=request.status,
            to_status=request.status,
            payload={
                "payment_id": str(created.id),
                "amount_fen": amount_fen,
                "invoice_count": invoice_count,
                "attempt_no": created.attempt_no,
            },
        )
        # H-006：原子幂等路径由 `run_atomic` 统一提交；普通路径保持原行为。
        if commit:
            await self._uow.commit()
        return {
            "payment": payment_payload(created),
            "invoice_total_fen": amount_fen,
            "invoice_count": invoice_count,
            "request_status": request.status,
            "request_version": request.version,
        }

    async def _create_payment_with_retry(
        self, *, request_id: uuid.UUID, amount_fen: int, actor_id: uuid.UUID
    ) -> Any:
        """创建付款单，尝试号撞了就重算一次。

        `attempt_no = MAX + 1` 在并发下两条新单可能算出同一个号，
        `uq_payment_attempt` 会挡住第二条。**只重试一次**：
        两次都撞说明有别的东西不对，那时该让人看见错误，而不是无限重算。
        """
        for attempt in range(2):
            attempt_no = await self._payments.next_attempt_no(request_id)
            try:
                return await self._payments.create(
                    request_id=request_id,
                    amount_fen=amount_fen,
                    created_by=actor_id,
                    attempt_no=attempt_no,
                )
            except IntegrityError as exc:
                await self._uow.rollback()
                if attempt == 1:
                    raise ConflictError(
                        "这张申请已经有一张有效付款单，或尝试序号冲突，请刷新后重试"
                    ) from exc
        raise AssertionError("unreachable")  # pragma: no cover

    async def pay_idempotent(
        self,
        *,
        payment_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
        idempotency_key: str,
        expected_version: int,
    ) -> dict[str, Any]:
        """带幂等的执行付款。"""

        async def work() -> dict[str, Any]:
            return await self.pay(
                payment_id=payment_id,
                actor_id=actor_id,
                roles=roles,
                department_id=department_id,
                expected_version=expected_version,
            )

        result = await self._idempotency.run(
            actor_id=actor_id,
            scope=SCOPE_PAY,
            key=idempotency_key,
            payload={"payment_id": str(payment_id), "version": expected_version},
            work=work,
            dump=lambda value: value,
        )
        return result.value

    async def pay(
        self,
        *,
        payment_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
        expected_version: int,
    ) -> dict[str, Any]:
        """执行付款：**这个系统里唯一真正动钱的操作**。

        实施计划 2467-2476 行的八步，一步不省，**顺序也不许调**：

            ① 主单 = INVOICED
            ② 三单匹配（有问题 → 422 + 问题列表）
            ③ **条件更新 `PENDING → PAID`，rowcount != 1 → 409**
            ④ settle：写 `SPEND(实付)` 与 `RELEASE(预留 − 实付)` 两笔流水
            ⑤ 主单 → PAID（条件更新）
            ⑥ 写事件（含实付与释放的差额）
            ⑦ commit

        **第 ③ 步为什么必须在第 ④ 步之前**：先抢到付款权的那一方才去动预算，
        抢输的一方在动钱之前就退出了。反过来的话，两个财务同时点"付款"
        会**各动一次预算**（`amount_spent` 加两次），而这是唯一真正动钱的地方。

        **第 ④ 步为什么是 `settle` 而不是 `spend`**：M7 那条规则是
        "实付小于预留则**显式释放**差额" —— 少了 RELEASE，差额会永久挂在
        `amount_reserved` 上：账面正常、日志不报，可用额度却虚低。
        `settle` 按实付与预留算出两条流水（金额换算在纯函数里）。
        """
        payment = await self._payments.get(payment_id)
        if payment is None:
            raise NotFoundError(f"付款单不存在：{payment_id}")

        scope = await self._scope_for(
            actor_id=actor_id, roles=roles, department_id=department_id
        )
        request = await self._requests.lock_request(
            payment.request_id, scope=scope, actor_id=actor_id
        )
        if request is None:
            raise NotFoundError(f"采购申请不存在：{payment.request_id}")
        if request.status != RequestStatus.INVOICED.value:
            raise ConflictError(
                f"这张单子现在是 {request.status}，不能付款"
                "（只有已收票（INVOICED）的申请可以付款）"
            )

        # ② 三单匹配 —— **动钱之前的最后一道关**。
        #    不能依赖"登记发票时校验过"：中间发票可能被作废、金额可能被改。
        precheck = await self.match_precheck(
            request_id=payment.request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )
        if not precheck["passed"]:
            # 这个事件必须先和 Outbox 一起提交，再抛 422；否则匹配失败只留在
            # HTTP 响应里，后续重试/换人时看不到“上次为什么没有付成”。
            await self._events.append(
                request_id=payment.request_id,
                event_type=INVOICE_MATCH_FAILED,
                actor_id=actor_id,
                from_status=request.status,
                to_status=request.status,
                payload={
                    "payment_id": str(payment.id),
                    "attempt_no": payment.attempt_no,
                    "issues": precheck["issues"],
                },
            )
            await self._uow.commit()
            raise BusinessError(
                "三单匹配未通过：" + "；".join(issue["message"] for issue in precheck["issues"]),
                status_code=422,
                code="MATCH_FAILED",
            )
        if int(payment.amount) != int(precheck["invoice_total_fen"]):
            raise BusinessError(
                "付款单金额已过期："
                f"建单时为 {int(payment.amount)} 分，"
                f"当前有效发票合计为 {int(precheck['invoice_total_fen'])} 分。"
                "本次付款未执行；请终止旧付款尝试后按新金额重新创建。",
                status_code=409,
                code="PAYMENT_AMOUNT_STALE",
            )

        # ③ 抢付款权（**在动预算之前**）
        if not await self._payments.mark_paid(payment_id):
            raise ConflictError("这张付款单已被处理（可能刚刚已付款），请刷新后重试")

        # ④ 预算结算：SPEND(实付) + RELEASE(差额)
        actual_fen = int(payment.amount)
        budget_id = request.budget_id
        released_fen = 0
        if budget_id is None:
            # M7 之前提交的历史单据：当时没有预留，也就没有可结转/可释放的额度。
            # **不报错**：把它当成"这笔钱不走预算"处理（与 M7 的 `_release_all` 同一口径）。
            actual_fen = int(payment.amount)
        else:
            try:
                plan = await self._budgets.settle(
                    budget_id=budget_id, request_id=payment.request_id, actual_fen=actual_fen
                )
            except BudgetError as exc:
                raise BusinessError(
                    str(exc), status_code=422, code="BUDGET_SETTLE_OVER_RESERVED"
                ) from exc
            released_fen = int(plan.release_fen)

        # ⑤ 主单推进（条件更新，带 version）
        moved = await self._requests.transition_status(
            request_id=payment.request_id,
            expected_version=expected_version,
            from_status=RequestStatus.INVOICED.value,
            to_status=RequestStatus.PAID.value,
            extra={},
        )
        if not moved:
            raise ConflictError("版本已过期，或状态已被其他人改变，请刷新后重试")

        await self._events.append(
            request_id=payment.request_id,
            event_type=PAYMENT_COMPLETED,
            actor_id=actor_id,
            from_status=RequestStatus.INVOICED.value,
            to_status=RequestStatus.PAID.value,
            payload={
                "payment_id": str(payment.id),
                # 实付与释放的差额都要记：流水里是两笔，事件里要有对应的两个数，
                # 否则事后对不上账时无法从时间线还原"当时释放了多少"
                "amount_fen": actual_fen,
                "released_fen": released_fen,
                "invoice_total_fen": precheck["invoice_total_fen"],
                "order_amount_fen": (
                    precheck["order"]["amount_fen"] if precheck["order"] else None
                ),
                "attempt_no": payment.attempt_no,
            },
        )
        await self._uow.commit()

        reloaded_payment = await self._payments.get(payment_id, populate_existing=True)
        assert reloaded_payment is not None  # 刚更新过
        reloaded_request = await self._requests.get_request(
            payment.request_id,
            scope=await self._scope_for(
                actor_id=actor_id, roles=roles, department_id=department_id
            ),
            actor_id=actor_id,
            populate_existing=True,
        )
        return {
            "payment": payment_payload(reloaded_payment),
            "request_status": reloaded_request.status,
            "request_version": reloaded_request.version,
            # 把两个数显式回给界面：财务点完"付款"要立刻看到
            # "付了多少、释放了多少"，而不是自己去算
            "amount_fen": actual_fen,
            "released_fen": released_fen,
        }

    async def mark_payment_failed(
        self,
        *,
        payment_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
        reason: str,
    ) -> dict[str, Any]:
        """把付款单标成 `FAILED`（**保留痕迹、允许重新发起**）。

        什么时候用它：外部付款通道失败（银行退回、账号不对）——
        **不是**"三单匹配没过"（那种情况付款单根本不该被创建/推进，
        而是让用户改发票）。所以这个用例**不**检查三单匹配。

        失败之后不再占用 `uq_payment_active`（索引条件是 `status <> 'FAILED'`），
        于是可以重新发起 —— 这正是那处设计要解决的问题。
        """
        payment = await self._payments.get(payment_id)
        if payment is None:
            raise NotFoundError(f"付款单不存在：{payment_id}")
        request = await self._require_visible_request(
            request_id=payment.request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )

        if not await self._payments.mark_failed(payment_id, reason=reason):
            raise ConflictError("这张付款单不是 PENDING 状态，不能标记为失败")

        await self._events.append(
            request_id=payment.request_id,
            event_type=PAYMENT_FAILED,
            actor_id=actor_id,
            # 状态不变：主单仍停在 INVOICED（还等着付）
            from_status=request.status,
            to_status=request.status,
            payload={
                "payment_id": str(payment.id),
                "amount_fen": int(payment.amount),
                "reason": reason,
                "attempt_no": payment.attempt_no,
            },
        )
        await self._uow.commit()
        failed = await self._payments.get(payment_id, populate_existing=True)
        assert failed is not None  # 刚更新过
        # 与 `create_payment` **同一个响应形状**：界面上的"付款单卡片"
        # 两种情况都要显示同样的东西（金额、状态、尝试号、有效发票合计），
        # 形状不一致就会逼前端写两套渲染。
        total_fen, count = await self._invoices.totals_of(payment.request_id)
        return {
            "payment": payment_payload(failed),
            "invoice_total_fen": total_fen,
            "invoice_count": count,
            "request_status": request.status,
            "request_version": request.version,
        }

    # ------------------------------------------------------------------ 退款（M16 / 16.2）

