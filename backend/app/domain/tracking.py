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
    payment_statuses: Sequence[str],
    refund_count: int,
) -> list[Stage]:
    stages: list[Stage] = []

    # 申请阶段的四态：终态（已付款/已归档）是"已完成"，不是永远"进行中"
    #（旧判据只分 DRAFT / 其余，PAID/CLOSED 的单子申请阶段一直显示进行中）。
    # 口径⑤（2026-12-21）：TERMINATED 也是终态，但不是"走完了"—— 归入"受阻/已终止"。
    if request_status in ('PAID', 'CLOSED'):
        request_state = STATE_DONE
    elif request_status in ('REJECTED', 'WITHDRAWN', 'DISCARDED', 'TERMINATED'):
        request_state = STATE_BLOCKED
    elif request_status == 'DRAFT':
        request_state = STATE_NOT_STARTED
    else:
        request_state = STATE_RUNNING
    stages.append(Stage('request', '采购申请', request_state, f'状态 {request_status}'))

    pending_roles: list[str] = []
    decided = sum(1 for t in tasks if t.get('status') in ('APPROVED', 'REJECTED'))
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

    if request_status == 'TERMINATED':
        # 口径⑤：终止之后询价不再进行 —— 有报价也停在那里，别显示成"待定标"
        sourcing_state = STATE_BLOCKED
        sourcing_detail = '申请已终止，询价与定标不再进行'
    elif quotation_count > 0:
        sourcing_state = STATE_DONE if order_status else STATE_RUNNING
        sourcing_detail = f'{quotation_count} 家报价' + ('，已定标' if order_status else '，待定标')
    elif request_status in ('SOURCING', 'AWARDED'):
        sourcing_state = STATE_RUNNING
        sourcing_detail = '询价中（尚无报价记录）'
    else:
        sourcing_state = STATE_NOT_STARTED
        sourcing_detail = '未到询价阶段'
    stages.append(Stage('sourcing', '询价与定标', sourcing_state, sourcing_detail))

    # 订单只有两档（OrderStatus：ORDERED / RECEIVED）：已下单即本阶段产出完成；
    # 收货后订单是 RECEIVED —— 旧表里没有这一档，收货完订单阶段反而显示"未开始"。
    # 'PARTIAL' 永不出现（整单收货，`PARTIALLY_RECEIVED` 按纪律已禁止），一并清掉。
    order_state = {
        'ORDERED': STATE_DONE,
        'RECEIVED': STATE_DONE,
    }.get(order_status or '', STATE_NOT_STARTED)
    stages.append(Stage('order', '订单', order_state, f'状态 {order_status}' if order_status else '未下单'))

    if receipt_status:
        receipt_state = STATE_DONE if receipt_status == 'RECEIVED' else STATE_RUNNING
    else:
        receipt_state = STATE_NOT_STARTED if order_status else STATE_NOT_STARTED
    stages.append(Stage('receipt', '收货', receipt_state, f'状态 {receipt_status}' if receipt_status else '未收货'))

    invoice_state = STATE_NOT_STARTED
    invoice_detail = '未登记发票'
    active_invoices = [s for s in invoice_statuses if s == 'ACTIVE']
    voided_invoices = [s for s in invoice_statuses if s == 'VOIDED']
    if active_invoices:
        invoice_state = STATE_DONE
        invoice_detail = f'{len(active_invoices)} 张有效发票'
    if voided_invoices and not active_invoices:
        # 只有"作废后没有有效票顶上"才算阻塞：旧票作废、新票重开之后
        # 阶段应回到正常 —— 旧判据是"出现过作废票就一直阻塞"，重开也清不掉。
        invoice_state = STATE_BLOCKED
        invoice_detail = f'登记过 {len(voided_invoices)} 张发票但均已作废（需重开有效发票）'
    elif voided_invoices:
        invoice_detail += f'；作废 {len(voided_invoices)} 张'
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
        if 'PAID' in payment_statuses:
            # 退款是正常业务动作（部分折让；纠错换票全额退款后会重付成功）：
            # 还有未冲正的成功付款就不算阻塞 —— 旧判据"出现过退款就永久
            # 异常阻塞"，纠错链正常走完也清不掉（与 B 组②给发票阶段做的
            # "作废后没有有效票顶上才算阻塞"是同一个方向的修正）。
            payment_detail += f'；退款 {refund_count} 笔'
        else:
            # 付款全部被冲正、且没有后续成功付款顶上 → 等待重付，才算阻塞
            payment_state = STATE_BLOCKED
            payment_detail += f'；退款 {refund_count} 笔（付款已全部冲正，待重新付款）'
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


def amount_summary(
    *,
    invoices: Sequence[Mapping[str, Any]],
    payments: Sequence[Mapping[str, Any]],
) -> dict[str, int]:
    """跟踪摘要的金额口径（纯函数 —— "求和"属于会静默算错的逻辑，按规则 11 只在这里做）。

        invoice_active_fen  只算**有效**发票：作废票不参与金额（与三单匹配同口径；
                            旧实现对全部发票求和，作废重开/纠错后必然算错）
        paid_gross_fen      成功付款（PAID + REFUNDED）毛额
        paid_net_fen        已付净额 = 毛额 − 已退，与预算的"已花"同账
                            （旧实现只算 PAID 毛额，退满后显示 0）
    """
    invoice_active_fen = sum(
        int(row.get('amount') or 0) for row in invoices if row.get('status') == 'ACTIVE'
    )
    successful = [p for p in payments if p.get('status') in ('PAID', 'REFUNDED')]
    paid_gross_fen = sum(int(row.get('amount') or 0) for row in successful)
    refunded_fen = sum(int(row.get('refunded_fen') or 0) for row in successful)
    return {
        'invoice_active_fen': invoice_active_fen,
        'paid_gross_fen': paid_gross_fen,
        'paid_net_fen': paid_gross_fen - refunded_fen,
    }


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
