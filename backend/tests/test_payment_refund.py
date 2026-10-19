"""退款金额的纯函数（M16 / 16.2）。

这个模块只有一个函数 `plan_refund`，但它决定的是**钱能退多少** ——
所以判定全部放在纯函数里，毫秒级可测，不依赖数据库、状态机或事务。

============================ 四条判定，顺序不能换 ============================
    ① 账自相矛盾（已退 > 实付、任一为负）→ `STATE_BROKEN`
    ② 退款额 < 1（0 或负）            → `AMOUNT_INVALID`
    ③ 退款额 > 可退余额               → `EXCEEDS_PAID`
    ④ 否则通过

① 必须在 ②③ 之前：账已经坏了的时候，"退 0 元"和"退超了"都只是表象 ——
继续按表象报错会把人的注意力引到错的字段上（该修的是账，不是这次输入）。
"""

from __future__ import annotations

import pytest

from app.domain.payment_refund import (
    CODE_AMOUNT_INVALID,
    CODE_EXCEEDS_PAID,
    CODE_STATE_BROKEN,
    RefundError,
    plan_refund,
)

pytestmark = pytest.mark.unit


def _plan(paid: int, before: int, requested: int):
    return plan_refund(paid_fen=paid, refunded_before_fen=before, requested_fen=requested)


def test_partial_refund_leaves_a_balance() -> None:
    """部分退：累计 300、可退 700、不是全退。"""
    plan = _plan(1_000, 0, 300)
    assert plan.refunded_after_fen == 300
    assert plan.remaining_before_fen == 1_000
    assert plan.remaining_after_fen == 700
    assert plan.is_full is False


def test_refund_of_exactly_the_balance_is_full() -> None:
    """退到与实付相等 → 全退（`is_full` 决定付款单要不要转 `REFUNDED`）。"""
    plan = _plan(1_000, 300, 700)
    assert plan.refunded_after_fen == 1_000
    assert plan.remaining_after_fen == 0
    assert plan.is_full is True


def test_one_fen_refund_is_allowed() -> None:
    """最小一笔 = 1 分。下限是 1 而不是 0 —— 0 元退款没有业务含义，只会脏流水。"""
    plan = _plan(10, 0, 1)
    assert plan.refunded_after_fen == 1
    assert plan.is_full is False


@pytest.mark.parametrize("requested", [0, -1, -100])
def test_zero_or_negative_amount_is_refused(requested: int) -> None:
    with pytest.raises(RefundError) as raised:
        _plan(1_000, 0, requested)
    assert raised.value.code == CODE_AMOUNT_INVALID


def test_refund_beyond_the_balance_is_refused() -> None:
    """**验收：已付金额不可超退。**"""
    with pytest.raises(RefundError) as raised:
        _plan(1_000, 300, 701)
    assert raised.value.code == CODE_EXCEEDS_PAID


def test_refund_on_an_already_full_refund_is_refused() -> None:
    with pytest.raises(RefundError) as raised:
        _plan(1_000, 1_000, 1)
    assert raised.value.code == CODE_EXCEEDS_PAID


@pytest.mark.parametrize(
    ("paid", "before"),
    [
        (1_000, 1_001),  # 已退 > 实付
        (1_000, -1),  # 已退为负
        (-1_000, 0),  # 实付为负
    ],
)
def test_broken_ledger_is_reported_as_broken_not_as_a_bad_input(paid: int, before: int) -> None:
    """账坏了就报"账坏了"：这类错要去核流水，而不是让财务改这次的金额。"""
    with pytest.raises(RefundError) as raised:
        _plan(paid, before, 100)
    assert raised.value.code == CODE_STATE_BROKEN
