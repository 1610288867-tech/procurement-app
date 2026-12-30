"""发票：列表 / 登记（幂等）/ 作废（原 settlement.py 逐字迁入，2026-12-02 拆分）。"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import date
from typing import Any

from sqlalchemy.exc import IntegrityError

from app.application.coordinators.settlement_core import SettlementOpsCore
from app.application.coordinators.settlement_shared import (
    SCOPE_ADD_INVOICE,
    invoice_payload,
)
from app.domain.enums import RequestStatus
from app.domain.events import (
    INVOICE_ADDED,
    INVOICE_VOIDED,
)
from app.domain.fulfillment import check_within_approved_amount
from app.domain.settlement_policy import (
    InvoiceError,
    can_void_invoice,
)
from app.errors import BusinessError, ConflictError, NotFoundError


class InvoicesOpsMixin(SettlementOpsCore):
    async def list_invoices(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
    ) -> list[Any]:
        """这张申请的发票列表（按登记时间正序）。"""
        await self._require_visible_request(
            request_id=request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )
        return await self._invoices.list_for_request(request_id)

    async def add_invoice_idempotent(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
        supplier_id: uuid.UUID,
        invoice_no: str,
        amount_fen: int,
        tax_amount_fen: int,
        issued_on: date | None,
        attachment_id: uuid.UUID | None,
        expected_version: int,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """带幂等的登记发票（边界层走这个）。

        载荷哈希含**票面的全部实质字段**（2B.2 / #26，2026-12-22）：
        同键但换了供应商、税额、开票日、附件或预期版本 = 改了主意 → 409，
        而不是静默拿回第一张票的结果（用户会以为第二张也登记上了）。
        发票号与金额只是其中两格 —— 只拦它们的话，
        "同键换供应商"会被当成重放，发票记到错误供应商头上。
        """

        async def work() -> dict[str, Any]:
            return await self.add_invoice(
                request_id=request_id,
                actor_id=actor_id,
                roles=roles,
                department_id=department_id,
                supplier_id=supplier_id,
                invoice_no=invoice_no,
                amount_fen=amount_fen,
                tax_amount_fen=tax_amount_fen,
                issued_on=issued_on,
                attachment_id=attachment_id,
                expected_version=expected_version,
            )

        result = await self._idempotency.run(
            actor_id=actor_id,
            scope=SCOPE_ADD_INVOICE,
            key=idempotency_key,
            payload={
                "request_id": str(request_id),
                "supplier_id": str(supplier_id),
                "invoice_no": invoice_no,
                "amount_fen": int(amount_fen),
                "tax_amount_fen": int(tax_amount_fen),
                "issued_on": issued_on.isoformat() if issued_on is not None else None,
                "attachment_id": (
                    str(attachment_id) if attachment_id is not None else None
                ),
                "expected_version": int(expected_version),
            },
            work=work,
            dump=lambda value: value,
        )
        return result.value

    async def add_invoice(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
        supplier_id: uuid.UUID,
        invoice_no: str,
        amount_fen: int,
        tax_amount_fen: int,
        issued_on: date | None,
        attachment_id: uuid.UUID | None,
        expected_version: int,
    ) -> dict[str, Any]:
        """登记一张发票。"""
        scope = await self._scope_for(
            actor_id=actor_id, roles=roles, department_id=department_id
        )
        request = await self._requests.lock_request(
            request_id, scope=scope, actor_id=actor_id
        )
        if request is None:
            raise NotFoundError(f"采购申请不存在：{request_id}")
        if request.status not in (
            # `RECEIVED`：第一次登记发票（会把它推到 INVOICED）
            RequestStatus.RECEIVED.value,
            # `INVOICED`：再登记第二、第三张（状态已经是 INVOICED，不重复推进）
            # —— 发票可以多张，所以这个状态必须也放行，否则"分批开票"只能用一次
            RequestStatus.INVOICED.value,
        ):
            raise ConflictError(
                f"这张单子现在是 {request.status}，不能登记发票"
                "（只有已收货（RECEIVED）及之后的状态可以；"
                "没收货就收票，等于跳过了验收这一环）"
            )

        # 版本栅栏对**每一次**登记都生效：第一次是条件更新（下面），
        # 第二张起主单不再推进，但过期版本同样要拒 —— 否则接口声明的
        # 409「版本过期」形同虚设，过期客户端的并发编辑会被静默接受。
        # 主单行已锁，这里的 version 就是库里的权威值。
        if (
            request.status == RequestStatus.INVOICED.value
            and int(request.version) != expected_version
        ):
            raise ConflictError("版本已过期，或状态已被其他人改变，请刷新后重试")

        order = await self._fulfillment.order_of(request_id)
        if order is None:  # pragma: no cover - 状态机保证 RECEIVED 一定有订单
            raise ConflictError("这张单子标着已收货，但找不到订单 —— 数据不一致，请人工核对")

        # ② 发票供应商必须**就是订单供应商**。放在登记时挡，是为了给一句人话；
        #    三单匹配里还会再判一次（那是动钱之前必然要过的关）。
        if supplier_id != order.supplier_id:
            raise BusinessError(
                "发票上的供应商与订单供应商不一致，不能登记"
                "（这张订单的供应商是另一位，请核对发票是否开错）",
                status_code=422,
                code="INVOICE_SUPPLIER_MISMATCH",
            )

        if amount_fen <= 0:
            raise BusinessError(
                "发票金额必须大于 0", status_code=422, code="INVOICE_AMOUNT_INVALID"
            )
        if tax_amount_fen < 0 or tax_amount_fen > amount_fen:
            # 税额大于总额意味着"价税合计"自相矛盾（数据库 CHECK 也拦，
            # 但这里给一句人话；两层不冲突：一层为了体验，一层为了不可能绕过）
            raise BusinessError(
                f"税额 {tax_amount_fen} 必须落在 0 到发票金额 {amount_fen} 之间",
                status_code=422,
                code="INVOICE_TAX_INVALID",
            )

        # 三单匹配的容差允许发票**高于**订单；订单顶格等于申请金额时，
        # 高出的容差就会超过预留，在付款时 422 卡死 —— 登记时就按申请金额拦
        #（与定标/下单同一个纯函数）。作废票不计入合计，纠错换票不受影响。
        active_total, _active_count = await self._invoices.totals_of(request_id)
        invoice_problem = check_within_approved_amount(
            proposed_amount_fen=active_total + amount_fen,
            request_amount_fen=int(request.amount_total),
            stage="发票",
        )
        if invoice_problem:
            raise BusinessError(
                invoice_problem, status_code=422, code="INVOICE_OVER_REQUEST_AMOUNT"
            )

        try:
            record = await self._invoices.create(
                request_id=request_id,
                supplier_id=supplier_id,
                invoice_no=invoice_no,
                amount_fen=amount_fen,
                tax_amount_fen=tax_amount_fen,
                issued_on=issued_on,
                attachment_id=attachment_id,
                created_by=actor_id,
            )
        except IntegrityError as exc:
            # `UNIQUE(request_id, invoice_no)`：同一张申请里这个号已经登记过了
            raise ConflictError(
                f"这张申请里已经登记过发票号 {invoice_no} 了"
                "（同一张申请内发票号不许重复；不同供应商的号各自独立）"
            ) from exc

        total_fen, count = await self._invoices.totals_of(request_id)

        # ④ 主单推进：**只在第一次登记发票时**推（RECEIVED → INVOICED）。
        #    第二张票再推一次会撞状态校验（那时已经不是 RECEIVED），
        #    所以这里必须判"是不是第一次"，而不是无脑调 transition_status。
        moved = False
        if request.status == RequestStatus.RECEIVED.value:
            moved = await self._requests.transition_status(
                request_id=request_id,
                expected_version=expected_version,
                from_status=RequestStatus.RECEIVED.value,
                to_status=RequestStatus.INVOICED.value,
                extra={},
            )
            if not moved:
                raise ConflictError("版本已过期，或状态已被其他人改变，请刷新后重试")

        await self._events.append(
            request_id=request_id,
            event_type=INVOICE_ADDED,
            actor_id=actor_id,
            from_status=request.status,
            # 第二次之后登记发票时主单已经是 INVOICED（没推进），
            # 所以 to_status 就是它当前的值 —— 时间线上这一条显示成"状态未变"，
            # 而 payload 里的 invoice_count 说明"又加了一张票"。
            to_status=RequestStatus.INVOICED.value,
            payload={
                "invoice_id": str(record.id),
                "invoice_no": record.invoice_no,
                "supplier_id": str(record.supplier_id),
                "amount_fen": int(record.amount),
                "tax_amount_fen": int(record.tax_amount),
                # 整单口径：匹配比的是"所有发票之和"，只记单张看不出全貌
                "invoice_total_fen": total_fen,
                "invoice_count": count,
                "attachment_id": str(attachment_id) if attachment_id else None,
            },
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
            "invoice": invoice_payload(record),
            "invoice_total_fen": total_fen,
            "invoice_count": count,
            "request_status": reloaded.status,
            "request_version": reloaded.version,
        }

    # ------------------------------------------------------------------ 作废发票

    async def void_invoice(
        self,
        *,
        invoice_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
        reason: str | None,
    ) -> dict[str, Any]:
        """作废一张发票。

        ============================ 作废是**状态变更**，不是删行 ============================
        为什么保留行：
            ① 审计 —— "这张票曾经登记过、后来作废了、谁作废的"必须查得出来
               （与 M9 的附件删除同一条口径，那也进时间线）；
            ② 发票号可以重新登记（部分唯一索引只约束**有效**发票），
               所以作废之后能按正确的号重录一遍 —— 这是最正常的纠错路径。

        ============================ 三条拒绝 ============================
            重复作废     → 409（不是"成功"：痕迹只有一条，不能让人以为做了两次）
            主单已过付款  → 409（钱已经按这张票付过；作废会让
                           "已付金额 vs 有效发票合计"在账上对不上 —— 票开错了
                           走「已付款错票纠错」，不走作废）
            可见范围外   → 404（发票继承它所属申请的可见范围）

        ⚠️ **不改主单状态**：主单留在 `INVOICED`。"这张单子收过票"是历史事实，
        不会因为票被作废而没发生过 —— 把状态退回去，会让"付过款的单子"
        与"收过票但票已作废的单子"在状态上长得一样。
        """
        invoice = await self._invoices.get(invoice_id)
        if invoice is None:
            raise NotFoundError(f"发票不存在：{invoice_id}")

        scope = await self._scope_for(
            actor_id=actor_id, roles=roles, department_id=department_id
        )
        request = await self._requests.lock_request(
            invoice.request_id, scope=scope, actor_id=actor_id
        )
        if request is None:
            raise NotFoundError(f"采购申请不存在：{invoice.request_id}")

        # 判定在领域层（`can_void_invoice`），这里只把它的结论翻译成 HTTP 语义
        try:
            can_void_invoice(status=invoice.status, request_status=request.status)
        except InvoiceError as exc:
            raise ConflictError(str(exc)) from exc

        if not await self._invoices.mark_voided(invoice_id):
            # 条件更新抢输了：另一个人刚刚作废了它（或它已不是 ACTIVE）
            raise ConflictError("这张发票刚刚已被作废，请刷新后重试")

        voided = await self._invoices.get(invoice_id, populate_existing=True)
        assert voided is not None  # 刚更新过

        # 作废之后重算合计（仍然是"有效发票之和"）—— 响应里带上，
        # 界面就能立刻显示"作废后合计少了多少"，不必再查一次
        total_fen, count = await self._invoices.totals_of(request.id)

        await self._events.append(
            request_id=request.id,
            event_type=INVOICE_VOIDED,
            actor_id=actor_id,
            # 状态没变：from == to（时间线上这一条显示成"状态未变"，
            # 靠 payload 里的发票号与原因说明发生了什么）
            from_status=request.status,
            to_status=request.status,
            payload={
                "invoice_id": str(voided.id),
                "invoice_no": voided.invoice_no,
                "amount_fen": int(voided.amount),
                "reason": reason,
                # 作废后的**有效**发票合计与张数
                "invoice_total_fen": total_fen,
                "invoice_count": count,
            },
        )
        await self._uow.commit()
        return {
            "invoice": invoice_payload(voided),
            "invoice_total_fen": total_fen,
            "invoice_count": count,
            "request_status": request.status,
            "request_version": request.version,
        }

    # ------------------------------------------------------------------ 三单匹配预检

