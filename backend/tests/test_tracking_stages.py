"""`derive_tracking_stages` 的纯函数单测 —— 跟踪页五档阶段派生。

这里是展示口径的权威：阶段派生错了不会报错，只会让用户看着一条
"已完成"的单子显示"进行中"（或反过来）。此前它没有任何测试，
三处派生错误（收货后订单"未开始"、PAID/CLOSED 申请"进行中"、
有过退款永久"异常阻塞"）就是这么溜进来的。
"""

from __future__ import annotations

import pytest

from app.domain.tracking import (
    STATE_BLOCKED,
    STATE_DONE,
    STATE_NOT_STARTED,
    STATE_RUNNING,
    derive_tracking_stages,
)

pytestmark = pytest.mark.unit


def _stages(**overrides) -> dict[str, str]:
    """按协调者的真实输入形状派生，返回 `{阶段 key: 状态}`。"""
    kwargs = dict(
        request_status="SOURCING",
        flow_status="APPROVED",
        steps=[],
        tasks=[{"status": "APPROVED", "role": "DEPT_MANAGER"}],
        quotation_count=0,
        order_status=None,
        receipt_status=None,
        invoice_statuses=[],
        payment_statuses=[],
        refund_count=0,
    )
    kwargs.update(overrides)
    return {stage.key: stage.state for stage in derive_tracking_stages(**kwargs)}


def test_paid_request_shows_request_stage_done() -> None:
    """PAID 的单子：申请阶段是"已完成"，整体也是"已完成"——不是"进行中"。"""
    stages = _stages(
        request_status="PAID",
        invoice_statuses=["ACTIVE"],
        payment_statuses=["PAID"],
        order_status="RECEIVED",
        receipt_status="RECEIVED",
        quotation_count=1,
    )
    assert stages["request"] == STATE_DONE
    assert stages["overall"] == STATE_DONE


def test_closed_request_shows_request_stage_done() -> None:
    assert _stages(request_status="CLOSED")["request"] == STATE_DONE


def test_received_order_is_done_not_not_started() -> None:
    """收货后订单状态是 RECEIVED：订单阶段必须显示"已完成"。

    旧状态表只有 ORDERED（和永不出现的 PARTIAL），RECEIVED 落进默认分支，
    收货完订单阶段反而显示"未开始"。
    """
    assert (
        _stages(order_status="RECEIVED", receipt_status="RECEIVED")["order"]
        == STATE_DONE
    )


def test_refund_with_successful_payment_is_not_blocked() -> None:
    """有退款但还有未冲正的成功付款（部分折让 / 纠错换票重付成功）→ 不阻塞。

    旧判据"出现过退款就永久异常阻塞"，纠错链正常走完也清不掉。
    """
    stages = _stages(payment_statuses=["PAID"], refund_count=1)
    assert stages["payment"] == STATE_DONE
    # 整体不被退款拖进阻塞
    assert stages["overall"] != STATE_BLOCKED


def test_all_payments_refunded_and_not_repaid_is_blocked() -> None:
    """付款全部被冲正、没有后续成功付款顶上 → 等待重付，算阻塞。"""
    stages = _stages(payment_statuses=["REFUNDED"], refund_count=1)
    assert stages["payment"] == STATE_BLOCKED


def test_existing_behaviour_does_not_regress() -> None:
    """既有判定不回退：草稿未开始、等待审批、驳回阻塞、作废票阻塞、失败付款阻塞。"""
    assert _stages(request_status="DRAFT", flow_status=None)["request"] == STATE_NOT_STARTED
    waiting = _stages(
        request_status="IN_APPROVAL",
        flow_status="RUNNING",
        tasks=[{"status": "APPROVED", "role": "DEPT_MANAGER"}, {"status": "PENDING", "role": "FINANCE"}],
    )
    assert waiting["request"] == STATE_RUNNING
    assert waiting["approval"] == "等待他人"
    assert _stages(request_status="REJECTED", flow_status="REJECTED")["approval"] == STATE_BLOCKED
    assert _stages(request_status="WITHDRAWN")["request"] == STATE_BLOCKED
    assert _stages(invoice_statuses=["VOIDED"])["invoice"] == STATE_BLOCKED
    assert _stages(invoice_statuses=["VOIDED", "ACTIVE"])["invoice"] == STATE_DONE
    assert _stages(payment_statuses=["FAILED"])["payment"] == STATE_BLOCKED
