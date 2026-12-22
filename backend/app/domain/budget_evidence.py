"""申请级预算证据的对账口径。

这一层只回答“流水、付款、退款三份账能不能互相对上”，不查询数据库，
也不判断“现在可不可以付款”。任何分区权限都在应用层处理。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

TERMINAL_RESERVATION_STATUSES = frozenset(
    {"WITHDRAWN", "REJECTED", "DISCARDED", "PAID", "CLOSED", "TERMINATED"}
)
SUCCESSFUL_PAYMENT_STATUSES = frozenset({"PAID", "REFUNDED"})


@dataclass(frozen=True)
class BudgetEvidenceTotals:
    """预算流水、付款账和退款账各自算出的事实。"""

    reserve_fen: int
    release_fen: int
    spend_fen: int
    #: SPEND 里“从预留结转”的那部分；纠错追加支出（`corrected_spend`）不算在内。
    settlement_spend_fen: int
    refund_fen: int
    reserved_outstanding_fen: int
    successful_payment_fen: int
    refund_record_fen: int
    net_spend_fen: int


@dataclass(frozen=True)
class BudgetEvidenceCheck:
    """一项独立对账结果；`expected/actual` 用来定位差异，而不是只报 false。"""

    code: str
    passed: bool
    expected_fen: int | None
    actual_fen: int | None
    message: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "passed": self.passed,
            "expected_fen": self.expected_fen,
            "actual_fen": self.actual_fen,
            "message": self.message,
        }


def _amount(row: Mapping[str, Any], field: str) -> int:
    value = row.get(field, 0)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field}必须是整数分")
    return value


def _ledger_order(row: Mapping[str, Any]) -> int:
    seq = row.get("seq", 0)
    if isinstance(seq, bool) or not isinstance(seq, int):
        return 0
    return seq


def settlement_spend_fen(transactions: Sequence[Mapping[str, Any]]) -> int:
    """SPEND 中“从预留结转”的部分 —— 纠错追加支出（`corrected_spend`）不占预留，必须剔除。

    判据来自账本顺序（`seq` 升序，即 `list_transactions_for_request` 的返回顺序）：
    结算永远发生在退款之前（钱先付出去才有得退），而纠错补差必然跟在
    全额退款之后。所以**第一笔 REFUND 之前**的 SPEND 是预留结转，
    之后的都是纠错追加。普通部分退款不写 SPEND，不受影响。
    """
    settlement = 0
    refunded_seen = False
    for row in sorted(transactions, key=_ledger_order):
        kind = row.get("kind")
        if kind == "REFUND":
            refunded_seen = True
        elif kind == "SPEND" and not refunded_seen:
            settlement += _amount(row, "amount_fen")
    return settlement


def budget_evidence_totals(
    *,
    transactions: Sequence[Mapping[str, Any]],
    payments: Sequence[Mapping[str, Any]],
    refunds: Sequence[Mapping[str, Any]],
) -> BudgetEvidenceTotals:
    reserve = sum(
        _amount(row, "amount_fen")
        for row in transactions
        if row.get("kind") == "RESERVE"
    )
    release = sum(
        _amount(row, "amount_fen")
        for row in transactions
        if row.get("kind") == "RELEASE"
    )
    spend = sum(
        _amount(row, "amount_fen") for row in transactions if row.get("kind") == "SPEND"
    )
    refund = sum(
        _amount(row, "amount_fen") for row in transactions if row.get("kind") == "REFUND"
    )
    successful_payment = sum(
        _amount(row, "amount_fen")
        for row in payments
        if row.get("status") in SUCCESSFUL_PAYMENT_STATUSES
    )
    refund_record = sum(_amount(row, "amount_fen") for row in refunds)
    settlement_spend = settlement_spend_fen(transactions)
    return BudgetEvidenceTotals(
        reserve_fen=reserve,
        release_fen=release,
        spend_fen=spend,
        settlement_spend_fen=settlement_spend,
        refund_fen=refund,
        # 只减“预留结转”的支出：纠错追加支出没有预留可结，减进去会把
        # 余额算成负数（纠错链 RESERVE R → SPEND P → RELEASE R−P →
        # REFUND P → SPEND N 会得出 −N），把本已结清的预留判成未结清。
        reserved_outstanding_fen=reserve - release - settlement_spend,
        successful_payment_fen=successful_payment,
        refund_record_fen=refund_record,
        net_spend_fen=spend - refund,
    )


def check_budget_evidence(
    *,
    request_status: str,
    transactions: Sequence[Mapping[str, Any]],
    payments: Sequence[Mapping[str, Any]],
    refunds: Sequence[Mapping[str, Any]],
    detached: bool = False,
) -> tuple[BudgetEvidenceTotals, list[BudgetEvidenceCheck]]:
    """计算预算证据的六项独立事实；任何一项失败都不遮住其他项。

    `detached=True` 表示当前申请没有关联预算行：仍核对付款/退款账，
    但跳过“历史终态预留必须结清”的当前预算行比较。
    """
    totals = budget_evidence_totals(
        transactions=transactions, payments=payments, refunds=refunds
    )
    refunded_by_payment = sum(
        _amount(row, "refunded_fen") for row in payments if row.get("refunded_fen")
    )
    checks = [
        BudgetEvidenceCheck(
            code="RESERVED_OUTSTANDING_NON_NEGATIVE",
            passed=totals.reserved_outstanding_fen >= 0,
            expected_fen=0,
            actual_fen=totals.reserved_outstanding_fen,
            message="该申请的预留余额不能小于 0。",
        )
    ]
    if not detached:
        passed = (
            totals.reserved_outstanding_fen == 0
            if request_status in TERMINAL_RESERVATION_STATUSES
            else totals.reserved_outstanding_fen >= 0
        )
        checks.append(
            BudgetEvidenceCheck(
                code="TERMINAL_RESERVATION_SETTLED",
                passed=passed,
                expected_fen=0 if request_status in TERMINAL_RESERVATION_STATUSES else None,
                actual_fen=totals.reserved_outstanding_fen,
                message="终态申请的历史预留必须已经释放或结转。",
            )
        )
    checks.extend(
        [
            BudgetEvidenceCheck(
                code="SUCCESSFUL_PAYMENT_MATCHES_SPEND",
                passed=totals.successful_payment_fen == totals.spend_fen,
                expected_fen=totals.successful_payment_fen,
                actual_fen=totals.spend_fen,
                message="预算 SPEND 合计应等于成功付款单金额合计。",
            ),
            BudgetEvidenceCheck(
                code="REFUND_RECORDS_MATCH_PAYMENT_TOTAL",
                passed=refunded_by_payment == totals.refund_record_fen,
                expected_fen=refunded_by_payment,
                actual_fen=totals.refund_record_fen,
                message="付款单累计已退金额应等于退款明细合计。",
            ),
            BudgetEvidenceCheck(
                code="REFUND_LEDGER_MATCHES_REFUND_RECORDS",
                passed=totals.refund_fen == totals.refund_record_fen,
                expected_fen=totals.refund_fen,
                actual_fen=totals.refund_record_fen,
                message="预算 REFUND 流水应等于退款明细合计。",
            ),
            BudgetEvidenceCheck(
                code="NET_SPEND_MATCHES_SUCCESSFUL_PAYMENTS",
                passed=totals.net_spend_fen
                == totals.successful_payment_fen - totals.refund_record_fen,
                expected_fen=totals.net_spend_fen,
                actual_fen=totals.successful_payment_fen - totals.refund_record_fen,
                message="净支出应等于成功付款减去退款明细。",
            ),
        ]
    )
    return totals, checks


__all__ = [
    "BudgetEvidenceCheck",
    "BudgetEvidenceTotals",
    "TERMINAL_RESERVATION_STATUSES",
    "SUCCESSFUL_PAYMENT_STATUSES",
    "budget_evidence_totals",
    "check_budget_evidence",
    "settlement_spend_fen",
]
