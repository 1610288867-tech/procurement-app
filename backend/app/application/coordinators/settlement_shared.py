"""结算域常量与响应体构造（2026-12-02 拆分迁入；发票/付款/退款 Mixin 与 settlement 本体共用）。"""

from __future__ import annotations

from typing import Any

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100

#: 幂等 scope：**端点标识**，写死在这里（与提交 / 撤回 / 定标 / 下单同一条约定）。
SCOPE_ADD_INVOICE = "POST:/api/v1/requests/{id}/invoices"
#: 8.4：创建付款单与执行付款各自的 scope。
#: **两者必须分开**：同一把 key 用在"建单"和"付款"上会串味 ——
#: 付款请求会拿到建单的响应体（形状还不同），而看起来一切正常。
SCOPE_CREATE_PAYMENT = "POST:/api/v1/requests/{id}/payments"
SCOPE_PAY = "POST:/api/v1/payments/{id}/pay"
SCOPE_REFUND = "POST:/api/v1/payments/{id}/refunds"
SCOPE_PAID_INVOICE_CORRECTION = "POST:/api/v1/payments/{id}/invoice-corrections"


def invoice_payload(record: Any) -> dict[str, Any]:
    """发票响应体。

    ⚠️ `amount_fen` / `tax_amount_fen` 是从记录的 `amount` / `tax_amount` 来的
    （列名不带单位后缀，响应字段带）。**只用这一个函数**生成发票的响应体，
    读接口与写接口都走它 —— 两个地方各拼一份就会出现
    "写接口说发票总额是 A、读接口说 B"这种两个说法（8.2 的
    `fully_received` 就是那么错的）。

    名字**不带下划线**：它要被边界层复用（读接口的列表也要用它）。
    私有名 + 跨层 import 是"看起来封装、实际还是耦合"的典型 ——
    要么公开它、要么让调用方自己拼一份（那才是真的会漂移）。
    """
    return {
        "id": str(record.id),
        "request_id": str(record.request_id),
        "supplier_id": str(record.supplier_id),
        "invoice_no": record.invoice_no,
        # ⚠️ `status` 必须在里面：列表**默认连作废的一起返回**（那是必须让人看见的事实），
        # 所以"哪张作废了"只能靠这个字段区分。少了它，界面上作废票与有效票长得一样 ——
        # 用户会以为作废没生效，或者以为那张票还能拿去付款。
        "status": record.status,
        "amount_fen": int(record.amount),
        "tax_amount_fen": int(record.tax_amount),
        "issued_on": record.issued_on.isoformat() if record.issued_on else None,
        "attachment_id": str(record.attachment_id) if record.attachment_id else None,
        "created_at": record.created_at.isoformat(),
    }


def payment_payload(record: Any) -> dict[str, Any]:
    """付款单响应体（读、写两条路共用 —— 与 `invoice_payload` 同一个理由）。

    ⚠️ `amount_fen` 是从记录的 `amount` 列来的；`paid_at` 只有付成功才有值。
    `attempt_no` 必须在里面：界面上要能说"这是第 2 次尝试"，
    否则多行 `FAILED`/`PENDING` 会让人以为系统重复建单了。
    """
    return {
        "id": str(record.id),
        "request_id": str(record.request_id),
        # 实付金额（分）= 有效发票金额之和
        "amount_fen": int(record.amount),
        "status": record.status,
        "attempt_no": int(record.attempt_no),
        "failure_reason": record.failure_reason,
        "created_by": str(record.created_by),
        "created_at": record.created_at.isoformat(),
        # 累计已退：界面上"可退余额"= `amount_fen - refunded_fen`，
        # 少这个字段财务就得自己去翻退款流水加总（加错了就是超退）
        "refunded_fen": int(record.refunded_fen),
        "paid_at": record.paid_at.isoformat() if record.paid_at else None,
    }


def refund_payload(record: Any, *, payment_id: Any) -> dict[str, Any]:
    """退款明细响应体。金额带 `_fen`，原因与操作者保留原始事实。"""
    return {
        "id": str(record.id),
        "payment_id": str(payment_id),
        "amount_fen": int(record.amount),
        "reason": record.reason,
        "created_by": str(record.created_by),
        "created_at": record.created_at.isoformat(),
    }


