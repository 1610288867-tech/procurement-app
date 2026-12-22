"""已付款错票纠错链（plan3 阶段 1.1）的集成验收。"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.database import SessionFactory
from app.domain.enums import RequestStatus
from app.domain.events import (
    INVOICE_ADDED,
    INVOICE_VOIDED,
    PAYMENT_COMPLETED,
    PAYMENT_CREATED,
    REFUND_COMPLETED,
)
from app.infrastructure.records.invoice import InvoiceRecord
from app.infrastructure.records.payment import PaymentRecord, PaymentRefundRecord
from app.infrastructure.records.purchase import RequestEventRecord
from tests.test_api_payments import (
    ORDER_AMOUNT_FEN,
    REQUEST_AMOUNT_FEN,
    World,
    _budget_numbers,
    _create_payment,
    _drive_to_invoiced,
    _pay,
)
from tests.test_api_payments import (
    threshold as payments_threshold,  # noqa: F401
)
from tests.test_api_payments import (
    world as world,  # noqa: F401
)

pytestmark = pytest.mark.integration


async def _paid_case(world: World) -> dict[str, object]:
    driven = await _drive_to_invoiced(world)
    created = await _create_payment(world, driven["request_id"])
    assert created.status_code == 201, created.text
    payment = created.json()["payment"]
    paid = await _pay(
        world, payment["id"], created.json()["request_version"]
    )
    assert paid.status_code == 200, paid.text
    return {
        **driven,
        "old_payment_id": payment["id"],
        "paid_version": paid.json()["request_version"],
    }


def _correction_body(case: dict[str, object], *, invoice_no: str) -> dict[str, object]:
    supplier = case["supplier"]
    assert isinstance(supplier, dict)
    return {
        "supplier_id": supplier["id"],
        "invoice_no": invoice_no,
        "amount_fen": ORDER_AMOUNT_FEN,
        "tax_amount_fen": 0,
        "issued_on": None,
        "attachment_id": None,
        "version": case["paid_version"],
    }


async def _correct(
    world: World,
    case: dict[str, object],
    *,
    body: dict[str, object] | None = None,
    key: str | None = None,
) -> AsyncClient:
    payment_id = str(case["old_payment_id"])
    return await world.finance.post(
        f"/api/v1/payments/{payment_id}/invoice-corrections",
        json=body or _correction_body(case, invoice_no=f"FIX-{uuid.uuid4().hex[:8].upper()}"),
        headers={"Idempotency-Key": key or uuid.uuid4().hex},
    )


async def _payment(payment_id: str) -> PaymentRecord:
    async with SessionFactory() as session:
        record = await session.get(PaymentRecord, uuid.UUID(payment_id))
    assert record is not None
    return record


async def test_full_correction_refunds_voids_reinvoices_and_repayes(
    world: World,
) -> None:
    case = await _paid_case(world)
    request_id = str(case["request_id"])
    old_invoice = (
        await world.finance.get(f"/api/v1/requests/{request_id}/invoices")
    ).json()[0]

    response = await _correct(world, case)
    assert response.status_code == 201, response.text
    body = response.json()

    old_payment = await _payment(str(case["old_payment_id"]))
    new_payment = await _payment(body["new_payment"]["id"])
    assert old_payment.status == "REFUNDED"
    assert int(old_payment.refunded_fen) == ORDER_AMOUNT_FEN
    assert new_payment.status == "PAID"
    assert new_payment.attempt_no == 2
    assert int(new_payment.amount) == ORDER_AMOUNT_FEN

    invoices = (
        await world.finance.get(f"/api/v1/requests/{request_id}/invoices")
    ).json()
    by_id = {item["id"]: item for item in invoices}
    assert by_id[old_invoice["id"]]["status"] == "VOIDED"
    assert body["replacement_invoice_id"] in by_id
    assert by_id[body["replacement_invoice_id"]]["status"] == "ACTIVE"
    assert by_id[body["replacement_invoice_id"]]["amount_fen"] == ORDER_AMOUNT_FEN

    assert body["request_status"] == RequestStatus.PAID.value
    assert body["request_version"] == int(case["paid_version"]) + 2
    assert body["refund_amount_fen"] == ORDER_AMOUNT_FEN
    assert body["second_payment_amount_fen"] == ORDER_AMOUNT_FEN


async def test_correction_after_partial_refund_is_refused_without_unlocking(
    world: World,
) -> None:
    case = await _paid_case(world)
    partial = await world.finance.post(
        f"/api/v1/payments/{case['old_payment_id']}/refunds",
        json={"amount_fen": 1, "reason": "部分冲正"},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert partial.status_code == 201, partial.text

    response = await _correct(world, case)
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "PAYMENT_REFUND_STATE_INVALID"
    assert (await _payment(str(case["old_payment_id"]))).status == "PAID"


async def test_over_amount_replacement_invoice_is_refused_and_rolled_back(
    world: World,
) -> None:
    """新票超过**申请审批金额** → 422，整链回滚。

    纠错换票不该成为"实付超过审批金额"的旁路：登记新票与正常登记发票
    走同一道闸（`check_within_approved_amount`）—— 超出预留的部分在付款时
    必然被拒，提前拦并整体回滚，而不是让单子卡死或静默超支。
    """
    case = await _paid_case(world)
    request_id = str(case["request_id"])
    old_invoice = (
        await world.finance.get(f"/api/v1/requests/{request_id}/invoices")
    ).json()[0]

    over_body = _correction_body(
        case, invoice_no=f"FIX-OVER-{uuid.uuid4().hex[:6].upper()}"
    )
    over_body["amount_fen"] = REQUEST_AMOUNT_FEN + 100
    response = await _correct(world, case, body=over_body)
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "INVOICE_OVER_REQUEST_AMOUNT"

    # 整链回滚：旧票仍 ACTIVE、没有新票、付款单未动（仍 PAID、未冲正）
    invoices = (
        await world.finance.get(f"/api/v1/requests/{request_id}/invoices")
    ).json()
    assert [item["status"] for item in invoices] == ["ACTIVE"]
    assert invoices[0]["id"] == old_invoice["id"]
    payment = await _payment(str(case["old_payment_id"]))
    assert payment.status == "PAID"
    assert int(payment.refunded_fen) == 0


async def test_archived_request_cannot_start_correction(world: World) -> None:
    case = await _paid_case(world)
    request_id = str(case["request_id"])
    closed = await world.finance.post(
        f"/api/v1/requests/{request_id}/close",
        json={"version": case["paid_version"]},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert closed.status_code == 200, closed.text

    body = _correction_body(case, invoice_no=f"FIX-{uuid.uuid4().hex[:8].upper()}")
    body["version"] = int(case["paid_version"]) + 1
    response = await _correct(world, case, body=body)
    assert response.status_code == 409, response.text


async def test_duplicate_correction_after_success_is_refused(world: World) -> None:
    case = await _paid_case(world)
    first = await _correct(world, case)
    assert first.status_code == 201, first.text

    response = await _correct(world, case)
    assert response.status_code == 409, response.text


async def test_invalid_replacement_changes_nothing(world: World) -> None:
    case = await _paid_case(world)
    other = await world.add_supplier("错误供应商")
    body = _correction_body(case, invoice_no=f"FIX-{uuid.uuid4().hex[:8].upper()}")
    body["supplier_id"] = other["id"]

    response = await _correct(world, case, body=body)
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "INVOICE_SUPPLIER_MISMATCH"

    payment = await _payment(str(case["old_payment_id"]))
    assert payment.status == "PAID"
    assert int(payment.refunded_fen) == 0
    async with SessionFactory() as session:
        statuses = list(
            (
                await session.execute(
                    select(InvoiceRecord.status).where(
                        InvoiceRecord.request_id == uuid.UUID(str(case["request_id"]))
                    )
                )
            ).scalars()
        )
    assert statuses == ["ACTIVE"]


async def test_concurrent_corrections_execute_once(world: World) -> None:
    case = await _paid_case(world)
    first_body = _correction_body(case, invoice_no=f"FIX-A-{uuid.uuid4().hex[:6].upper()}")
    second_body = _correction_body(case, invoice_no=f"FIX-B-{uuid.uuid4().hex[:6].upper()}")

    first, second = await asyncio.gather(
        _correct(world, case, body=first_body),
        _correct(world, case, body=second_body),
    )
    status_codes = sorted([first.status_code, second.status_code])
    assert status_codes == [201, 409], f"{first.text}\n{second.text}"

    async with SessionFactory() as session:
        payment_count = len(
            list(
                (
                    await session.execute(
                        select(PaymentRecord.id).where(
                            PaymentRecord.request_id
                            == uuid.UUID(str(case["request_id"]))
                        )
                    )
                ).scalars()
            )
        )
        refund_rows = list(
            (
                await session.execute(
                    select(PaymentRefundRecord).where(
                        PaymentRefundRecord.payment_id
                        == uuid.UUID(str(case["old_payment_id"]))
                    )
                )
            ).scalars()
        )
    assert payment_count == 2
    assert len(refund_rows) == 1


async def test_correction_chain_appends_complete_ordered_events(world: World) -> None:
    case = await _paid_case(world)
    response = await _correct(world, case)
    assert response.status_code == 201, response.text

    async with SessionFactory() as session:
        rows = list(
            (
                await session.execute(
                    select(RequestEventRecord.event_type, RequestEventRecord.seq)
                    .where(
                        RequestEventRecord.request_id
                        == uuid.UUID(str(case["request_id"]))
                    )
                    .order_by(RequestEventRecord.seq)
                )
            ).all()
        )
    kinds = [row[0] for row in rows]
    assert {
        REFUND_COMPLETED,
        INVOICE_VOIDED,
        INVOICE_ADDED,
        PAYMENT_CREATED,
        PAYMENT_COMPLETED,
    } <= set(kinds)
    correction_start = kinds.index(REFUND_COMPLETED)
    chain = kinds[correction_start:]
    assert chain.index(INVOICE_VOIDED) < chain.index(INVOICE_ADDED)
    assert chain.index(INVOICE_ADDED) < chain.index(PAYMENT_COMPLETED)


async def test_correction_keeps_spent_at_equal_replacement_amount(world: World) -> None:
    """**验收：等额新票纠错后，预算已花保持 N，不得被全额退款清零。**

    纠错链 = ①退整笔旧票款 + ④按新票绝对额记账。若 ④ 只按差额 N−P 调整，
    等额票的 `amount_spent` 会被清零 —— 净流出 24,000 分却记 0，可用额度虚高。
    """
    case = await _paid_case(world)
    assert world.budget_id is not None
    assert (await _budget_numbers(world.budget_id))[2] == ORDER_AMOUNT_FEN

    response = await _correct(world, case)
    assert response.status_code == 201, response.text

    _, reserved, spent = await _budget_numbers(world.budget_id)
    assert spent == ORDER_AMOUNT_FEN
    assert reserved == 0


async def test_correction_with_larger_replacement_sets_spent_to_new_amount(
    world: World,
) -> None:
    case = await _paid_case(world)
    assert world.budget_id is not None
    larger = ORDER_AMOUNT_FEN + 2_000

    body = _correction_body(case, invoice_no=f"FIX-{uuid.uuid4().hex[:8].upper()}")
    body["amount_fen"] = larger
    response = await _correct(world, case, body=body)
    assert response.status_code == 201, response.text

    _, _, spent = await _budget_numbers(world.budget_id)
    assert spent == larger, "spent 终态必须等于新票绝对额，而不是差额 N−P"


async def test_correction_with_smaller_replacement_sets_spent_to_new_amount(
    world: World,
) -> None:
    case = await _paid_case(world)
    assert world.budget_id is not None
    smaller = ORDER_AMOUNT_FEN - 4_000

    body = _correction_body(case, invoice_no=f"FIX-{uuid.uuid4().hex[:8].upper()}")
    body["amount_fen"] = smaller
    response = await _correct(world, case, body=body)
    assert response.status_code == 201, response.text

    _, _, spent = await _budget_numbers(world.budget_id)
    assert spent == smaller
