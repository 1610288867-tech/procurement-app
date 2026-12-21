from __future__ import annotations

import pytest

from app.domain.budget_evidence import budget_evidence_totals, check_budget_evidence

pytestmark = pytest.mark.unit


def _tx(kind: str, amount: int) -> dict:
    return {"kind": kind, "amount_fen": amount}


def _payment(
    amount: int,
    *,
    status: str = "PAID",
    refunded: int = 0,
) -> dict:
    return {"status": status, "amount_fen": amount, "refunded_fen": refunded}


def test_complete_reserve_spend_and_partial_refund_is_balanced() -> None:
    transactions = [
        _tx("RESERVE", 100_000),
        _tx("SPEND", 90_000),
        _tx("RELEASE", 10_000),
        _tx("REFUND", 20_000),
    ]
    payments = [_payment(90_000, refunded=20_000)]
    refunds = [{"payment_id": "p", "amount_fen": 20_000}]

    totals, checks = check_budget_evidence(
        request_status="PAID",
        transactions=transactions,
        payments=payments,
        refunds=refunds,
    )

    assert totals.reserve_fen == 100_000
    assert totals.spend_fen == 90_000
    assert totals.refund_fen == 20_000
    assert totals.reserved_outstanding_fen == 0
    assert totals.successful_payment_fen == 90_000
    assert totals.refund_record_fen == 20_000
    assert totals.net_spend_fen == 70_000
    assert [check.passed for check in checks] == [True] * len(checks)


def test_pending_and_failed_payments_do_not_count_as_successful() -> None:
    totals = budget_evidence_totals(
        transactions=[],
        payments=[_payment(100, status="PENDING"), _payment(200, status="FAILED")],
        refunds=[],
    )
    assert totals.successful_payment_fen == 0
    assert totals.net_spend_fen == 0


def test_approval_in_progress_may_have_outstanding_reservation() -> None:
    _, checks = check_budget_evidence(
        request_status="IN_APPROVAL",
        transactions=[_tx("RESERVE", 50_000)],
        payments=[],
        refunds=[],
    )
    assert checks[0].passed
    assert checks[1].passed


def test_successful_payment_mismatch_is_located() -> None:
    _, checks = check_budget_evidence(
        request_status="PAID",
        transactions=[_tx("RESERVE", 100), _tx("SPEND", 90)],
        payments=[_payment(80)],
        refunds=[],
    )
    mismatch = next(item for item in checks if item.code == "SUCCESSFUL_PAYMENT_MATCHES_SPEND")
    assert mismatch.passed is False
    assert mismatch.expected_fen == 80
    assert mismatch.actual_fen == 90


def test_refund_mismatches_are_located_independently() -> None:
    _, checks = check_budget_evidence(
        request_status="PAID",
        transactions=[_tx("RESERVE", 100), _tx("SPEND", 100), _tx("REFUND", 10)],
        payments=[_payment(100, refunded=20)],
        refunds=[{"payment_id": "p", "amount_fen": 15}],
    )
    by_code = {check.code: check for check in checks}
    assert by_code["REFUND_RECORDS_MATCH_PAYMENT_TOTAL"].expected_fen == 20
    assert by_code["REFUND_RECORDS_MATCH_PAYMENT_TOTAL"].actual_fen == 15
    assert by_code["REFUND_LEDGER_MATCHES_REFUND_RECORDS"].expected_fen == 10
    assert by_code["REFUND_LEDGER_MATCHES_REFUND_RECORDS"].actual_fen == 15


def test_negative_reserved_outstanding_is_rejected() -> None:
    _, checks = check_budget_evidence(
        request_status="IN_APPROVAL",
        transactions=[_tx("RESERVE", 100), _tx("RELEASE", 200)],
        payments=[],
        refunds=[],
    )
    assert checks[0].passed is False
    assert checks[0].actual_fen == -100


def test_detached_historical_evidence_skips_terminal_reservation_settlement() -> None:
    _, checks = check_budget_evidence(
        request_status="CLOSED",
        transactions=[_tx("RESERVE", 100), _tx("RELEASE", 100)],
        payments=[],
        refunds=[],
        detached=True,
    )
    assert all(check.code != "TERMINAL_RESERVATION_SETTLED" for check in checks)


def test_paid_invoice_correction_chain_is_balanced() -> None:
    """错票纠错链：全额退款后按新票绝对额追加支出，不占预留。

    账本（seq 升序）：RESERVE R → SPEND P → RELEASE R−P → REFUND P → SPEND N。
    预留已在第一次结算时全部结清；第二笔 SPEND 是无预留的纠错追加，
    减进预留余额会把本已结清的账算成 −N —— 那是对账口径错误，不是账有问题。
    """
    transactions = [
        {"kind": "RESERVE", "amount_fen": 100_000, "seq": 1},
        {"kind": "SPEND", "amount_fen": 90_000, "seq": 2},
        {"kind": "RELEASE", "amount_fen": 10_000, "seq": 3},
        {"kind": "REFUND", "amount_fen": 90_000, "seq": 4},
        {"kind": "SPEND", "amount_fen": 70_000, "seq": 5},
    ]
    payments = [
        _payment(90_000, status="REFUNDED", refunded=90_000),
        _payment(70_000, refunded=0),
    ]
    refunds = [{"amount_fen": 90_000}]

    totals, checks = check_budget_evidence(
        request_status="PAID",
        transactions=transactions,
        payments=payments,
        refunds=refunds,
    )

    assert totals.settlement_spend_fen == 90_000
    assert totals.spend_fen == 160_000
    assert totals.reserved_outstanding_fen == 0
    assert totals.net_spend_fen == 70_000
    assert [check.code for check in checks if not check.passed] == []
