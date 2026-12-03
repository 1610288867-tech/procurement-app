"""采购全链路跟踪的派生逻辑（2026-12-02 阶段二.4，只读）。

状态档固定五档：未开始 / 进行中 / 等待他人 / 异常阻塞 / 已完成。
这里是**纯函数**：输入各域的只读快照，输出阶段列表与阻塞原因；
不查库、不改库，所有输入都由协调者从既有表读出（不新增写入流程）。
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Stage:
    key: str
    title: str
    state: str
    detail: str = ''


STATE_NOT_STARTED = '未开始'
STATE_RUNNING = '进行中'
STATE_WAITING = '等待他人'
STATE_BLOCKED = '异常阻塞'
STATE_DONE = '已完成'


def derive_tracking_stages(
    *,
    request_status: str,
    flow_status: str | None,
    steps: Sequence[Mapping[str, Any]],
    tasks: Sequence[Mapping[str, Any]],
    quotation_count: int,
    order_status: str | None,
    receipt_status: str | None,
    invoice_statuses: Sequence[str],
    voided_invoice: bool,
    payment_statuses: Sequence[str],
    refund_count: int,
) -> list[Stage]:
    stages: list[Stage] = []

    request_state = STATE_RUNNING if request_status != 'DRAFT' else STATE_NOT_STARTED
    if request_status in ('REJECTED', 'WITHDRAWN', 'DISCARDED'):
        request_state = STATE_BLOCKED
    stages.append(Stage('request', '采购申请', request_state, f'状态 {request_status}'))

    pending_roles: list[str] = []
    decided = sum(1 for t in tasks if t.get('status') in ('APPROVED', 'REJECTED', 'SKIPPED'))
    for t in tasks:
        if t.get('status') == 'PENDING':
            role = str(t.get('role') or '')
            if role not in pending_roles:
                pending_roles.append(role)
    if flow_status == 'RUNNING':
        approval_state = STATE_WAITING if pending_roles else STATE_RUNNING
        approved_count = len([x for x in tasks if x.get('status') == 'APPROVED'])
        waiting = '、'.join(pending_roles) or '系统'
        detail = '已批 ' + str(approved_count) + ' 级；等待：' + waiting
    elif flow_status == 'APPROVED':
        approval_state = STATE_DONE
        detail = f'全部 {len(tasks)} 级审批通过'
    elif flow_status == 'REJECTED':
        approval_state = STATE_BLOCKED
        detail = '审批驳回'
    elif flow_status == 'CANCELLED':
        approval_state = STATE_BLOCKED
        detail = '审批流已取消（撤回/丢弃）'
    else:
        approval_state = STATE_NOT_STARTED
        detail = '尚未提交审批'
    if decided and flow_status == 'RUNNING' and not pending_roles:
        approval_state = STATE_RUNNING
    stages.append(Stage('approval', '审批', approval_state, detail))

    if quotation_count > 0:
        sourcing_state = STATE_DONE if order_status else STATE_RUNNING
        sourcing_detail = f'{quotation_count} 家报价' + ('，已定标' if order_status else '，待定标')
    elif request_status in ('SOURCING', 'AWARDED'):
        sourcing_state = STATE_RUNNING
        sourcing_detail = '询价中（尚无报价记录）'
    else:
        sourcing_state = STATE_NOT_STARTED
        sourcing_detail = '未到询价阶段'
    stages.append(Stage('sourcing', '询价与定标', sourcing_state, sourcing_detail))

    order_state = {
        'ORDERED': STATE_DONE,
        'PARTIAL': STATE_RUNNING,
    }.get(order_status or '', STATE_NOT_STARTED if request_status in ('DRAFT', 'SOURCING', 'AWARDED') else STATE_NOT_STARTED)
    stages.append(Stage('order', '订单', order_state, f'状态 {order_status}' if order_status else '未下单'))

    if receipt_status:
        receipt_state = STATE_DONE if receipt_status == 'RECEIVED' else STATE_RUNNING
    else:
        receipt_state = STATE_NOT_STARTED if order_status else STATE_NOT_STARTED
    stages.append(Stage('receipt', '收货', receipt_state, f'状态 {receipt_status}' if receipt_status else '未收货'))

    invoice_state = STATE_NOT_STARTED
    invoice_detail = '未登记发票'
    if invoice_statuses:
        invoice_state = STATE_DONE
        invoice_detail = f'{len(invoice_statuses)} 张发票'
    if voided_invoice:
        invoice_state = STATE_BLOCKED
        invoice_detail += '（存在作废发票——需确认重开）'
    stages.append(Stage('invoice', '发票', invoice_state, invoice_detail))

    if payment_statuses:
        payment_state = STATE_DONE
        payment_detail = f'付款 {len(payment_statuses)} 笔'
        if 'FAILED' in payment_statuses:
            payment_state = STATE_BLOCKED
            payment_detail += '（含失败付款——可重新发起）'
    else:
        payment_state = STATE_NOT_STARTED
        payment_detail = '未付款'
    if refund_count:
        payment_state = STATE_BLOCKED
        payment_detail += f'；退款 {refund_count} 笔'
    stages.append(Stage('payment', '付款与退款', payment_state, payment_detail))

    done = ('PAID', 'CLOSED')
    if request_status in done and approval_state == STATE_DONE:
        overall = STATE_DONE
    elif any(s.state == STATE_BLOCKED for s in stages):
        overall = STATE_BLOCKED
    elif request_status == 'DRAFT':
        overall = STATE_NOT_STARTED
    else:
        overall = STATE_RUNNING
    stages.insert(0, Stage('overall', '整体', overall, ''))
    return stages


def match_summary(
    *,
    order_amount_fen: int | None,
    invoice_amount_fen: int,
    paid_amount_fen: int,
) -> dict[str, Any]:
    """三单匹配的只读摘要：订单 / 发票 / 付款三个金额是否一致。

    与正式匹配校验（settlement.match_precheck）互补：这里是**展示用**汇总，
    不做拦截判定 —— 拦截语义在结算域，展示语义在这里。
    """
    return {
        'order_amount_fen': order_amount_fen,
        'invoice_amount_fen': invoice_amount_fen,
        'paid_amount_fen': paid_amount_fen,
        'invoice_matches_order': (order_amount_fen == invoice_amount_fen) if order_amount_fen is not None else None,
        'paid_matches_invoice': paid_amount_fen == invoice_amount_fen if invoice_amount_fen else None,
    }
