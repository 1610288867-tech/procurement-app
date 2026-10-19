"""退款冲正（M16 / 16.2）：**纯函数，不 import 任何框架。**

============================ 为什么"退款"不是把 PAID 改回去 ============================
`PAID` 说的是"钱付出去了"，这件事**发生过**。把它改成 `REFUNDED` 会抹掉两个事实：
付过多少、什么时候付的。所以：

    部分退款  → 状态仍是 `PAID`，`refunded_fen` 记累计退回额
    全额退款  → 状态进 `REFUNDED`（**累计退款 = 实付**，钱最终回来了）

金额的权威是 `refunded_fen` 与 `amount` 两个数，状态只是它们的人话摘要。
这也是"已付金额不可超退"能算清楚的前提：可退额 = `amount - refunded_fen`。

============================ 冲正的两条边 ============================
1. **不能超退**：`requested > amount - refunded` → 拒绝。
   注意它比的是**实付**，不是预留、也不是订单金额 —— 退的钱不能超过付出去的钱。
2. **一次退一分也是退**：`requested < 1` 拒绝。零元流水没有意义，
   只会让对账多出一行噪音（与 `budget_transactions.amount > 0` 同一口径）。

============================ 为什么返回"计划"而不是布尔值 ============================
用例层要拿它去写三处：`payments.refunded_fen`、付款状态、预算的反向流水。
把"退完之后是什么样"一次算出来，三处就不会各算一遍、各错一处。
"""

from __future__ import annotations

from dataclasses import dataclass

#: 一次退款的最小金额（分）。0 元退款只会制造噪音行。
REFUND_MIN_FEN = 1

#: 请求金额不合法（<= 0）。
CODE_AMOUNT_INVALID = "REFUND_AMOUNT_INVALID"
#: 退款额超过"实付 − 已退"。
CODE_EXCEEDS_PAID = "REFUND_EXCEEDS_PAID"
#: 账本身不一致（已退额 > 实付额）。这不是用户输入错，而是数据出了问题。
CODE_STATE_BROKEN = "REFUND_STATE_BROKEN"


class RefundError(ValueError):
    """退款规则不满足。带 `code` 供边界层转成统一错误体。"""

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class RefundPlan:
    """一次退款的完整结果（**退之前**算出来，供三处写入共用）。"""

    paid_fen: int
    refunded_before_fen: int
    requested_fen: int

    @property
    def refunded_after_fen(self) -> int:
        return self.refunded_before_fen + self.requested_fen

    @property
    def remaining_before_fen(self) -> int:
        return self.paid_fen - self.refunded_before_fen

    @property
    def remaining_after_fen(self) -> int:
        return self.paid_fen - self.refunded_after_fen

    @property
    def is_full(self) -> bool:
        """这一次退完之后是不是**全额**退完（决定付款单进不进 `REFUNDED`）。"""
        return self.refunded_after_fen == self.paid_fen


def plan_refund(
    *, paid_fen: int, refunded_before_fen: int, requested_fen: int
) -> RefundPlan:
    """校验并算出这次退款的结果。不合法就抛 `RefundError`。

    校验顺序是刻意的：**先看账对不对**（`CODE_STATE_BROKEN`），再看请求金额。
    反过来的话，账已经坏了的时候用户会收到"金额不合法"，把问题指向他。
    """
    if paid_fen < 0 or refunded_before_fen < 0 or refunded_before_fen > paid_fen:
        raise RefundError(
            f"付款账不一致：实付 {paid_fen} 分、已退 {refunded_before_fen} 分",
            code=CODE_STATE_BROKEN,
        )
    if requested_fen < REFUND_MIN_FEN:
        raise RefundError("退款金额必须大于 0", code=CODE_AMOUNT_INVALID)

    remaining = paid_fen - refunded_before_fen
    if requested_fen > remaining:
        raise RefundError(
            f"退款金额 {requested_fen} 分超过可退余额 {remaining} 分"
            f"（实付 {paid_fen} 分，已退 {refunded_before_fen} 分）",
            code=CODE_EXCEEDS_PAID,
        )
    return RefundPlan(
        paid_fen=paid_fen,
        refunded_before_fen=refunded_before_fen,
        requested_fen=requested_fen,
    )


__all__ = [
    "CODE_AMOUNT_INVALID",
    "CODE_EXCEEDS_PAID",
    "CODE_STATE_BROKEN",
    "REFUND_MIN_FEN",
    "RefundError",
    "RefundPlan",
    "plan_refund",
]
