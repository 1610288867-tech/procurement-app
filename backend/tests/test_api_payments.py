"""付款与归档的集成测试（M10 / 8.4）：真数据库 + 真 HTTP。

验收项对齐实施计划 2486-2495 行的清单：

    未收货就创建付款单 → **422/409**
    故意让发票金额超容差 → 付款 **422** 并列出具体差异
    **两个人同时点"付款"，只有一个成功，另一个 409；`amount_spent` 只增加一次**
    付款成功后：已预留减少、已花增加、**总额不变**
    **预留 1000 元、实付 900 元 → `amount_spent` +900、该申请 `amount_reserved` 归零、
      流水里有 `SPEND 900` 和 `RELEASE 100`**
    `FAILED` 之后允许重新发起（部分唯一索引 `WHERE status <> 'FAILED'` 的作用）

============================ 这套用例的核心是"钱的算对没有" ============================
所以断言全部落在**预算表的三个数**与**流水表的两行**上，而不是只看响应码：
`amount_total` 不变、`amount_reserved` 与 `amount_spent` 此消彼长、
差额必须有一条 `RELEASE`。这三条**错了不会报错**，只会让账慢慢不对。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.coordinators.settlement import build_settlement_coordinator
from app.database import SessionFactory
from app.domain.enums import PAYMENT_REFUNDED, TX_REFUND, TX_RELEASE, TX_SPEND, RequestStatus
from app.domain.permissions import (
    ROLE_DEPT_HEAD,
    ROLE_DEPT_MANAGER,
    ROLE_FINANCE,
    ROLE_PROCUREMENT,
    ROLE_RECEIVER,
    ROLE_REQUESTER,
    RequestScope,
)
from app.errors import BusinessError, ConflictError
from app.infrastructure.records.approval import ApprovalFlowRecord, ApprovalTaskRecord
from app.infrastructure.records.attachment import AttachmentRecord
from app.infrastructure.records.auth import UserRecord
from app.infrastructure.records.catalog import (
    BudgetRecord,
    BudgetTransactionRecord,
    DepartmentRecord,
    PurchaseCategoryRecord,
    SupplierRecord,
)
from app.infrastructure.records.fulfillment import (
    GoodsReceiptLineRecord,
    GoodsReceiptRecord,
    PurchaseOrderLineRecord,
    PurchaseOrderRecord,
)
from app.infrastructure.records.invoice import InvoiceRecord
from app.infrastructure.records.payment import PaymentRecord, PaymentRefundRecord
from app.infrastructure.records.purchase import (
    IdempotencyRecord,
    PurchaseItemRecord,
    PurchaseRequestRecord,
    RequestEventRecord,
)
from app.infrastructure.records.sourcing import QuotationRecord
from app.infrastructure.repositories.idempotency_repo import IdempotencyRepository
from app.infrastructure.repositories.purchase_repo import PurchaseRepository
from app.main import app
from tests.conftest import Account, UserFactory, create_budget, login_as
from tests.outbox_cleanup import purge_event_outbox

pytestmark = pytest.mark.integration

HIGH_THRESHOLD = 100_000_000

FULL_POLICY = {
    "steps": [
        {"order": 10, "role": "DEPT_MANAGER", "mode": "SINGLE", "when": {"gte": ["amount_fen", 0]}},
        {"order": 20, "role": "DEPT_HEAD", "mode": "SINGLE", "when": {"gte": ["amount_fen", 100_000]}},
    ],
}

#: 订单金额 = (10 + 2) × 2000 分 = 24000 分 = 240 元
ORDER_AMOUNT_FEN = 24_000
#: 申请金额 = (10 + 2) × 50000 分 = 600000 分 = 6000 元。
#: ⚠️ 必须 >= 100000 分才够得到第二级审批（`DEPT_HEAD`）。
REQUEST_AMOUNT_FEN = 600_000
#: 预算总额（分）= 10000 元。够大，便于观察"释放差额"。
BUDGET_AMOUNT_FEN = 1_000_000
ITEM_UNIT_PRICE_FEN = 50_000


def _code(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10].upper()}"


@pytest.fixture(autouse=True)
def threshold(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[int]:
    monkeypatch.setenv("SOURCING_THRESHOLD_FEN", str(HIGH_THRESHOLD))
    from app.config import get_settings

    get_settings.cache_clear()
    yield HIGH_THRESHOLD
    get_settings.cache_clear()


class World:
    def __init__(self) -> None:
        self.departments: list[uuid.UUID] = []
        self.categories: list[uuid.UUID] = []
        self.budgets: list[uuid.UUID] = []
        self.requests: list[uuid.UUID] = []
        self.actors: list[uuid.UUID] = []
        self.suppliers: list[uuid.UUID] = []
        self.category: dict = {}
        self.budget_id: uuid.UUID | None = None
        self.admin_client: AsyncClient
        self.requester: AsyncClient
        self.manager: AsyncClient
        self.head: AsyncClient
        self.procurement: AsyncClient
        self.receiver: AsyncClient
        self.finance: AsyncClient
        self.finance2: AsyncClient
        self._factory: UserFactory

    async def make(
        self, roles: list[str], department_id: uuid.UUID | None
    ) -> tuple[AsyncClient, Account]:
        account = await self._factory(roles=roles, department_id=department_id)
        self.actors.append(account.id)
        client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        await login_as(client, account)
        return client, account

    async def add_supplier(self, name: str = "付款供应商") -> dict:
        response = await self.admin_client.post(
            "/api/v1/admin/suppliers",
            json={"name": f"{name}-{uuid.uuid4().hex[:6]}", "code": _code("SUP")},
        )
        assert response.status_code == 201, response.text
        body = response.json()
        self.suppliers.append(uuid.UUID(body["id"]))
        return body

    async def purge(self) -> None:
        async with SessionFactory() as session:
            await purge_event_outbox(
                session,
                request_ids=self.requests,
                actor_ids=self.actors,
            )
            if self.requests:
                await session.execute(
                    delete(PaymentRecord).where(
                        PaymentRecord.request_id.in_(self.requests)
                    )
                )
                await session.execute(
                    delete(InvoiceRecord).where(
                        InvoiceRecord.request_id.in_(self.requests)
                    )
                )
                receipt_ids = select(GoodsReceiptRecord.id).where(
                    GoodsReceiptRecord.request_id.in_(self.requests)
                )
                await session.execute(
                    delete(GoodsReceiptLineRecord).where(
                        GoodsReceiptLineRecord.receipt_id.in_(receipt_ids)
                    )
                )
                await session.execute(
                    delete(GoodsReceiptRecord).where(
                        GoodsReceiptRecord.request_id.in_(self.requests)
                    )
                )
                order_ids = select(PurchaseOrderRecord.id).where(
                    PurchaseOrderRecord.request_id.in_(self.requests)
                )
                await session.execute(
                    delete(PurchaseOrderLineRecord).where(
                        PurchaseOrderLineRecord.order_id.in_(order_ids)
                    )
                )
                await session.execute(
                    delete(PurchaseOrderRecord).where(
                        PurchaseOrderRecord.request_id.in_(self.requests)
                    )
                )
                await session.execute(
                    delete(QuotationRecord).where(
                        QuotationRecord.request_id.in_(self.requests)
                    )
                )
                await session.execute(
                    delete(AttachmentRecord).where(
                        AttachmentRecord.request_id.in_(self.requests)
                    )
                )
                await session.execute(
                    delete(ApprovalTaskRecord).where(
                        ApprovalTaskRecord.request_id.in_(self.requests)
                    )
                )
                await session.execute(
                    delete(ApprovalFlowRecord).where(
                        ApprovalFlowRecord.request_id.in_(self.requests)
                    )
                )
                await session.execute(
                    delete(BudgetTransactionRecord).where(
                        BudgetTransactionRecord.request_id.in_(self.requests)
                    )
                )
                await session.execute(
                    delete(RequestEventRecord).where(
                        RequestEventRecord.request_id.in_(self.requests)
                    )
                )
                await session.execute(
                    delete(PurchaseItemRecord).where(
                        PurchaseItemRecord.request_id.in_(self.requests)
                    )
                )
                await session.execute(
                    delete(PurchaseRequestRecord).where(
                        PurchaseRequestRecord.id.in_(self.requests)
                    )
                )
            if self.actors:
                await session.execute(
                    delete(IdempotencyRecord).where(
                        IdempotencyRecord.actor_id.in_(self.actors)
                    )
                )
                await session.execute(
                    delete(ApprovalTaskRecord).where(
                        ApprovalTaskRecord.decided_by.in_(self.actors)
                    )
                )
                await session.execute(
                    delete(QuotationRecord).where(
                        QuotationRecord.created_by.in_(self.actors)
                    )
                )
                await session.execute(
                    delete(PurchaseOrderRecord).where(
                        PurchaseOrderRecord.created_by.in_(self.actors)
                    )
                )
                await session.execute(
                    delete(PaymentRecord).where(
                        PaymentRecord.created_by.in_(self.actors)
                    )
                )
            if self.suppliers:
                await session.execute(
                    delete(SupplierRecord).where(SupplierRecord.id.in_(self.suppliers))
                )
            if self.budgets:
                await session.execute(
                    delete(BudgetRecord).where(BudgetRecord.id.in_(self.budgets))
                )
            if self.categories:
                await session.execute(
                    delete(PurchaseCategoryRecord).where(
                        PurchaseCategoryRecord.id.in_(self.categories)
                    )
                )
            if self.departments:
                await session.execute(
                    delete(UserRecord).where(
                        UserRecord.username.like("t-%"),
                        UserRecord.department_id.in_(self.departments),
                    )
                )
                await session.execute(
                    delete(DepartmentRecord).where(
                        DepartmentRecord.id.in_(self.departments)
                    )
                )
            await session.commit()


@pytest.fixture
async def world(
    admin_client: AsyncClient,
    user_factory: UserFactory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[World]:
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    from app.config import get_settings

    get_settings.cache_clear()

    state = World()
    state.admin_client = admin_client
    state._factory = user_factory

    department = (
        await admin_client.post(
            "/api/v1/admin/departments", json={"name": "付款测试部", "code": _code("TDEP")}
        )
    ).json()
    state.departments.append(uuid.UUID(department["id"]))
    dept_id = uuid.UUID(department["id"])

    category = (
        await admin_client.post(
            "/api/v1/admin/categories",
            json={
                "name": "付款测试品类",
                "code": _code("TCAT"),
                "approval_policy": FULL_POLICY,
            },
        )
    ).json()
    state.categories.append(uuid.UUID(category["id"]))
    state.category = category

    budget = await create_budget(
        admin_client,
        department_id=department["id"],
        category_id=category["id"],
        amount_fen=BUDGET_AMOUNT_FEN,
    )
    state.budgets.append(uuid.UUID(budget["id"]))
    state.budget_id = uuid.UUID(budget["id"])

    state.requester, _ = await state.make([ROLE_REQUESTER], dept_id)
    state.manager, _ = await state.make([ROLE_DEPT_MANAGER], dept_id)
    state.head, _ = await state.make([ROLE_DEPT_HEAD], dept_id)
    state.procurement, _ = await state.make([ROLE_PROCUREMENT], dept_id)
    state.receiver, _ = await state.make([ROLE_RECEIVER], dept_id)
    state.finance, _ = await state.make([ROLE_FINANCE], dept_id)
    # 第二个财务账号：用来验"两个人同时付款只有一个成功"
    state.finance2, _ = await state.make([ROLE_FINANCE], dept_id)

    try:
        yield state
    finally:
        for client in (
            state.requester,
            state.manager,
            state.head,
            state.procurement,
            state.receiver,
            state.finance,
            state.finance2,
        ):
            await client.aclose()
        await state.purge()
        get_settings.cache_clear()


# ------------------------------------------------------------------ 辅助


async def _approve_my_level(client: AsyncClient, request_id: str) -> None:
    todo = (await client.get("/api/v1/approvals/tasks")).json()
    mine = [item for item in todo["items"] if item["request"]["id"] == request_id]
    assert mine, f"这个账号的待办里没有这张单子：{request_id}"
    task = mine[0]["task"]
    response = await client.post(
        f"/api/v1/approvals/tasks/{task['id']}/approve",
        json={"version": task["version"]},
    )
    assert response.status_code == 200, response.text


async def _version(request_id: str) -> int:
    async with SessionFactory() as session:
        return int(
            (
                await session.execute(
                    select(PurchaseRequestRecord.version).where(
                        PurchaseRequestRecord.id == uuid.UUID(request_id)
                    )
                )
            ).scalar_one()
        )


async def _budget_numbers(budget_id: uuid.UUID) -> tuple[int, int, int]:
    """`(总额, 已预留, 已花)` —— 这三个数是本阶段所有断言的核心。"""
    async with SessionFactory() as session:
        row = (
            await session.execute(
                select(
                    BudgetRecord.amount_total,
                    BudgetRecord.amount_reserved,
                    BudgetRecord.amount_spent,
                ).where(BudgetRecord.id == budget_id)
            )
        ).one()
    return int(row[0]), int(row[1]), int(row[2])


async def _transactions(request_id: str) -> list[tuple[str, int]]:
    """这张申请的预算流水 `[(类型, 金额)]`，按写入次序。"""
    async with SessionFactory() as session:
        rows = await session.execute(
            select(BudgetTransactionRecord.kind, BudgetTransactionRecord.amount)
            .where(BudgetTransactionRecord.request_id == uuid.UUID(request_id))
            .order_by(BudgetTransactionRecord.seq)
        )
    return [(kind, int(amount)) for kind, amount in rows.all()]


async def _drive_to_invoiced(
    world: World, *, invoice_amount_fen: int | None = None, deal_unit_price_fen: int = 2_000
) -> dict:
    """把一张单子推到 `INVOICED`（收货完 + 登记了一张发票）。

    `invoice_amount_fen` 默认等于订单金额（匹配通过）；传别的值就能造出超容差。
    """
    draft = await world.requester.post(
        "/api/v1/requests", json={"category_id": world.category["id"], "title": "付款单"}
    )
    body = draft.json()
    world.requests.append(uuid.UUID(body["id"]))

    items = await world.requester.put(
        f"/api/v1/requests/{body['id']}/items",
        json={
            "version": body["version"],
            "items": [
                {
                    "name": "A4 复印纸",
                    "quantity": 10,
                    "unit": "包",
                    "unit_price_fen": ITEM_UNIT_PRICE_FEN,
                },
                {
                    "name": "订书机",
                    "quantity": 2,
                    "unit": "台",
                    "unit_price_fen": ITEM_UNIT_PRICE_FEN,
                },
            ],
        },
    )
    assert items.status_code == 200, items.text

    submitted = await world.requester.post(
        f"/api/v1/requests/{body['id']}/submit",
        json={"version": items.json()["version"]},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert submitted.status_code == 200, submitted.text
    await _approve_my_level(world.manager, body["id"])
    await _approve_my_level(world.head, body["id"])

    supplier = await world.add_supplier()
    quoted = await world.procurement.post(
        f"/api/v1/requests/{body['id']}/quotations",
        json={"supplier_id": supplier["id"], "amount_fen": deal_unit_price_fen},
    )
    assert quoted.status_code == 201, quoted.text

    version = await _version(body["id"])
    awarded = await world.procurement.post(
        f"/api/v1/requests/{body['id']}/award",
        json={"supplier_id": supplier["id"], "version": version},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert awarded.status_code == 200, awarded.text

    version = await _version(body["id"])
    placed = await world.procurement.post(
        f"/api/v1/requests/{body['id']}/orders",
        json={"version": version},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert placed.status_code == 201, placed.text
    order_lines = placed.json()["lines"]

    version = await _version(body["id"])
    received = await world.receiver.post(
        f"/api/v1/requests/{body['id']}/receipts",
        json={
            "accepted": {line["id"]: line["quantity"] for line in order_lines},
            "note": None,
            "version": version,
        },
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert received.status_code == 201, received.text

    version = await _version(body["id"])
    invoice = await world.finance.post(
        f"/api/v1/requests/{body['id']}/invoices",
        json={
            "supplier_id": supplier["id"],
            "invoice_no": _code("INV"),
            "amount_fen": (
                ORDER_AMOUNT_FEN if invoice_amount_fen is None else invoice_amount_fen
            ),
            "tax_amount_fen": 0,
            "issued_on": None,
            "attachment_id": None,
            "version": version,
        },
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert invoice.status_code == 201, invoice.text
    return {
        "request_id": body["id"],
        "supplier": supplier,
        "order": placed.json()["order"],
    }


async def _create_payment(
    world: World,
    request_id: str,
    *,
    client: AsyncClient | None = None,
    key: str | None = None,
):
    return await (client or world.finance).post(
        f"/api/v1/requests/{request_id}/payments",
        headers={"Idempotency-Key": key or uuid.uuid4().hex},
    )


async def _pay(
    world: World,
    payment_id: str,
    version: int,
    *,
    client: AsyncClient | None = None,
    key: str | None = None,
):
    return await (client or world.finance).post(
        f"/api/v1/payments/{payment_id}/pay",
        json={"version": version},
        headers={"Idempotency-Key": key or uuid.uuid4().hex},
    )


async def _close(world: World, request_id: str, version: int, *, client: AsyncClient | None = None):
    return await (client or world.finance).post(
        f"/api/v1/requests/{request_id}/close", json={"version": version}
    )


async def test_invoice_and_payment_writers_serialize_on_the_request_row(
    world: World,
) -> None:
    driven = await _drive_to_invoiced(world)
    request_id = uuid.UUID(driven["request_id"])
    scope = RequestScope(sees_all=True)

    first = SessionFactory()
    second = SessionFactory()
    try:
        first_locked = await PurchaseRepository(first).lock_request(
            request_id, scope=scope, actor_id=world.actors[0]
        )
        assert first_locked is not None
        assert first_locked.status == RequestStatus.INVOICED.value

        async def contend() -> PurchaseRequestRecord | None:
            return await PurchaseRepository(second).lock_request(
                request_id, scope=scope, actor_id=world.actors[0]
            )

        blocked = asyncio.create_task(contend())
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(blocked), timeout=0.2)
        await first.rollback()
        assert await asyncio.wait_for(blocked, timeout=2) is not None
    finally:
        await first.rollback()
        await second.rollback()
        await first.close()
        await second.close()


async def _stale_finance_context(
    world: World, request_id: uuid.UUID
) -> tuple[AsyncSession, uuid.UUID, uuid.UUID | None, int]:
    """在一个独立会话里预读 INVOICED，模拟“拿到锁之前”的旧状态。"""
    me = (await world.finance.get("/api/v1/auth/me")).json()
    actor_id = uuid.UUID(me["id"])
    department_id = uuid.UUID(me["department_id"]) if me.get("department_id") else None
    session = SessionFactory()
    stale = await PurchaseRepository(session).get_request(
        request_id,
        scope=RequestScope(sees_all=True),
        actor_id=actor_id,
    )
    assert stale is not None
    assert stale.status == RequestStatus.INVOICED.value
    return session, actor_id, department_id, stale.version


async def test_payment_committed_first_invalidates_void_lock_holder(
    world: World,
) -> None:
    """付款先提交后，已经预读过 INVOICED 的作废会话必须重读到 PAID 并拒绝。"""
    driven = await _drive_to_invoiced(world)
    created = await _create_payment(world, driven["request_id"])
    assert created.status_code == 201, created.text
    payment = created.json()["payment"]

    stale_session, actor_id, department_id, _ = await _stale_finance_context(
        world, uuid.UUID(driven["request_id"])
    )
    session = stale_session
    try:
        paid = await _pay(world, payment["id"], created.json()["request_version"])
        assert paid.status_code == 200, paid.text

        invoices = (
            await world.finance.get(
                f"/api/v1/requests/{driven['request_id']}/invoices"
            )
        ).json()
        invoice_id = uuid.UUID(invoices[0]["id"])
        coordinator = build_settlement_coordinator(
            session, claim_session_factory=SessionFactory
        )
        with pytest.raises(ConflictError):
            await coordinator.void_invoice(
                invoice_id=invoice_id,
                actor_id=actor_id,
                roles=[ROLE_FINANCE],
                department_id=department_id,
                reason="付款后不应允许作废",
            )

        after = (
            await world.finance.get(
                f"/api/v1/requests/{driven['request_id']}/invoices"
            )
        ).json()
        assert next(row for row in after if row["id"] == str(invoice_id))["status"] == "ACTIVE"
    finally:
        await session.rollback()
        await session.close()


async def test_payment_committed_first_invalidates_add_invoice_lock_holder(
    world: World,
) -> None:
    """付款先提交后，已经预读过 INVOICED 的补票会话不能再向 PAID 单补票。"""
    driven = await _drive_to_invoiced(world)
    created = await _create_payment(world, driven["request_id"])
    payment = created.json()["payment"]

    stale_session, actor_id, department_id, stale_version = await _stale_finance_context(
        world, uuid.UUID(driven["request_id"])
    )
    session = stale_session
    try:
        paid = await _pay(world, payment["id"], created.json()["request_version"])
        assert paid.status_code == 200, paid.text

        coordinator = build_settlement_coordinator(
            session, claim_session_factory=SessionFactory
        )
        with pytest.raises(ConflictError, match="不能登记发票"):
            await coordinator.add_invoice(
                request_id=uuid.UUID(driven["request_id"]),
                actor_id=actor_id,
                roles=[ROLE_FINANCE],
                department_id=department_id,
                supplier_id=uuid.UUID(driven["supplier"]["id"]),
                invoice_no=_code("LATEINV"),
                amount_fen=ORDER_AMOUNT_FEN,
                tax_amount_fen=0,
                issued_on=None,
                attachment_id=None,
                expected_version=stale_version,
            )

        listed = (
            await world.finance.get(
                f"/api/v1/requests/{driven['request_id']}/invoices"
            )
        ).json()
        assert len(listed) == 1
    finally:
        await session.rollback()
        await session.close()


async def test_void_committed_first_invalidates_pay_lock_holder(
    world: World,
) -> None:
    """作废先提交后，已经预读过 INVOICED 的付款会话仍必须按最新有效发票拒绝。"""
    driven = await _drive_to_invoiced(world)
    created = await _create_payment(world, driven["request_id"])
    payment = created.json()["payment"]
    invoices = (
        await world.finance.get(
            f"/api/v1/requests/{driven['request_id']}/invoices"
        )
    ).json()

    stale_session, actor_id, department_id, stale_version = await _stale_finance_context(
        world, uuid.UUID(driven["request_id"])
    )
    session = stale_session
    try:
        voided = await world.finance.post(
            f"/api/v1/invoices/{invoices[0]['id']}/void",
            json={"reason": "先作废，再尝试付款"},
        )
        assert voided.status_code == 200, voided.text

        coordinator = build_settlement_coordinator(
            session, claim_session_factory=SessionFactory
        )
        with pytest.raises(BusinessError, match="三单匹配未通过"):
            await coordinator.pay(
                payment_id=uuid.UUID(payment["id"]),
                actor_id=actor_id,
                roles=[ROLE_FINANCE],
                department_id=department_id,
                expected_version=stale_version,
            )

        current = (
            await world.finance.get(
                f"/api/v1/payments/{payment['id']}"
            )
        ).json()
        assert current["status"] == "PENDING"
        assert all(
            kind not in {TX_SPEND, TX_RELEASE}
            for kind, _ in await _transactions(driven["request_id"])
        )
    finally:
        await session.rollback()
        await session.close()


# ================================================================ 1. 创建付款单


async def test_create_payment_only_needs_invoice_not_a_match(world: World) -> None:
    """**创建付款单只校验"已收票 + 有有效发票"**，不跑三单匹配（实施计划 2429 行）。

    这里让发票金额**超容差**（订单 240 元、开票 300 元）—— 付款单**仍然建得出来**，
    因为匹配跑在"执行付款"那一刻。这条用例把那个时机口径钉死：
    如果在创建时就拦，用户在预检页改完发票前根本没法开始付款流程。
    """
    driven = await _drive_to_invoiced(world, invoice_amount_fen=30_000)
    response = await _create_payment(world, driven["request_id"])
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["payment"]["status"] == "PENDING"
    assert body["payment"]["amount_fen"] == 30_000, "金额取有效发票之和"
    assert body["request_status"] == RequestStatus.INVOICED.value, "钱还没动，主单不变"
    assert body["payment"]["attempt_no"] == 1


async def test_create_payment_before_invoiced_is_refused(world: World) -> None:
    """**验收：没收货（没收票）就创建付款单 → 409。**

    状态机里 `RECEIVED` 之前没有通向 `INVOICED` 的转移，所以"收货才能付款"
    是在**状态**上强制的，不是靠前端按钮控制（业务规则第 7 条）。
    """
    driven = await _drive_to_invoiced(world)
    # 另起一张只到 DRAFT 的单子
    draft = await world.requester.post(
        "/api/v1/requests", json={"category_id": world.category["id"], "title": "还没收货"}
    )
    body = draft.json()
    world.requests.append(uuid.UUID(body["id"]))

    response = await _create_payment(world, body["id"])
    assert response.status_code == 409, response.text
    assert "不能创建付款单" in response.json()["error"]["message"]
    del driven  # 只是为了让 driven 的清理生效（它把申请登记进了 world）


async def test_no_active_invoice_is_refused(world: World) -> None:
    """发票**全部作废**之后创建付款单 → **422**（不是带着 0 元建出来）。"""
    driven = await _drive_to_invoiced(world)
    request_id = driven["request_id"]
    listed = (await world.finance.get(f"/api/v1/requests/{request_id}/invoices")).json()
    assert len(listed) == 1
    voided = await world.finance.post(
        f"/api/v1/invoices/{listed[0]['id']}/void", json={"reason": "先作废"}
    )
    assert voided.status_code == 200, voided.text

    response = await _create_payment(world, request_id)
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "NO_ACTIVE_INVOICE"


async def test_second_active_payment_is_refused(world: World) -> None:
    """同一张申请再建一张付款单 → **409**（部分唯一索引 + 入口校验两层）。"""
    driven = await _drive_to_invoiced(world)
    first = await _create_payment(world, driven["request_id"])
    assert first.status_code == 201, first.text

    second = await _create_payment(world, driven["request_id"])
    assert second.status_code == 409, second.text
    assert "已经有一张付款单" in second.json()["error"]["message"]


async def test_create_payment_is_idempotent(world: World) -> None:
    """同键重放创建付款单 → 逐字节相同的响应，且库里只有一张。"""
    driven = await _drive_to_invoiced(world)
    key = uuid.uuid4().hex
    first = await world.finance.post(
        f"/api/v1/requests/{driven['request_id']}/payments",
        headers={"Idempotency-Key": key},
    )
    assert first.status_code == 201, first.text
    replay = await world.finance.post(
        f"/api/v1/requests/{driven['request_id']}/payments",
        headers={"Idempotency-Key": key},
    )
    assert replay.status_code == 201, replay.text
    assert replay.json() == first.json()

    async with SessionFactory() as session:
        count = len(
            list(
                (
                    await session.scalars(
                        select(PaymentRecord.id).where(
                            PaymentRecord.request_id == uuid.UUID(driven["request_id"])
                        )
                    )
                ).all()
            )
        )
    assert count == 1


async def test_create_payment_requires_finance_role(world: World) -> None:
    """采购创建付款单 → **403**（付款是财务的职权）。"""
    driven = await _drive_to_invoiced(world)
    response = await _create_payment(world, driven["request_id"], client=world.procurement)
    assert response.status_code == 403, response.text


# ================================================================ 2. 执行付款：验收 8.4


async def test_pay_settles_budget_and_releases_the_difference(world: World) -> None:
    """**验收：预留 1000 元、实付 900 元 → `amount_spent` +900、该申请
    `amount_reserved` 归零、流水里有 `SPEND 900` 和 `RELEASE 100`。**

    ============================ 这条用例怎么造出"实付 < 预留" ============================
    预留发生在**提交**那一刻，按**申请金额**（6000 元）预留；
    实付是按**有效发票之和**（= 订单金额 240 元）付。
    所以差额 = 6000 − 240 = 5760 元 —— 这就是"询价压价之后订单小于申请"
    在预算上的必然结果，也正是 M7 那条"差额必须显式释放"存在的理由。

    ⚠️ 断言落在**三个数**与**两行流水**上，不只看响应码：
    少了 RELEASE 那 5760 元会永久挂在 `amount_reserved` 上 ——
    账面正常、日志不报，可用额度却虚低。
    """
    driven = await _drive_to_invoiced(world)
    request_id = driven["request_id"]
    assert world.budget_id is not None

    reserved_before = await _budget_numbers(world.budget_id)
    assert reserved_before[0] == BUDGET_AMOUNT_FEN, "总额全程不变"
    assert reserved_before[1] == REQUEST_AMOUNT_FEN, "提交时按申请金额预留 6000 元"
    assert reserved_before[2] == 0

    created = await _create_payment(world, request_id)
    assert created.status_code == 201, created.text
    payment_id = created.json()["payment"]["id"]

    version = await _version(request_id)
    response = await _pay(world, payment_id, version)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["request_status"] == RequestStatus.PAID.value
    assert body["amount_fen"] == ORDER_AMOUNT_FEN == 24_000
    assert body["released_fen"] == REQUEST_AMOUNT_FEN - ORDER_AMOUNT_FEN == 576_000

    total, reserved, spent = await _budget_numbers(world.budget_id)
    assert total == BUDGET_AMOUNT_FEN, "总额不变"
    assert spent == ORDER_AMOUNT_FEN, "amount_spent 只按实付增加"
    assert reserved == 0, "该申请的预留必须归零（差额显式释放）"

    kinds = await _transactions(request_id)
    assert (TX_SPEND, ORDER_AMOUNT_FEN) in kinds
    assert (TX_RELEASE, REQUEST_AMOUNT_FEN - ORDER_AMOUNT_FEN) in kinds

    evidence = (
        await world.finance.get(f"/api/v1/requests/{request_id}/control-evidence")
    ).json()
    assert evidence["schema_version"] == "1.1"
    assert evidence["record"]["sourcing"]["status"] == "OK"
    assert evidence["record"]["sourcing"]["data"]["quotation_count"] == 1
    assert evidence["record"]["fulfillment"]["status"] == "OK"
    assert evidence["record"]["fulfillment"]["data"]["order"]["amount_fen"] == ORDER_AMOUNT_FEN
    assert evidence["record"]["fulfillment"]["data"]["lines"][0]["unit"] == "包"


async def test_pay_moves_status_and_writes_the_event(world: World) -> None:
    """付款把主单推到 `PAID`，事件里记下**实付与释放的差额两个数**。"""
    driven = await _drive_to_invoiced(world)
    request_id = driven["request_id"]
    created = await _create_payment(world, request_id)
    payment_id = created.json()["payment"]["id"]
    version = await _version(request_id)

    response = await _pay(world, payment_id, version)
    assert response.status_code == 200, response.text

    timeline = (await world.requester.get(f"/api/v1/requests/{request_id}/timeline")).json()
    last = timeline["events"][-1]
    assert last["event_type"] == "PAYMENT_COMPLETED"
    assert last["from_status"] == RequestStatus.INVOICED.value
    assert last["to_status"] == RequestStatus.PAID.value
    assert last["payload"]["amount_fen"] == ORDER_AMOUNT_FEN
    assert last["payload"]["released_fen"] == REQUEST_AMOUNT_FEN - ORDER_AMOUNT_FEN


async def test_pay_is_refused_when_the_match_fails(world: World) -> None:
    """**验收：发票金额超容差 → 付款 422 并列出具体差异。**

    这是"收货才能付款、金额要匹配"两条业务规则真正的执行点
    （实施计划 2478 行：第 2 步不能省）。
    """
    driven = await _drive_to_invoiced(world, invoice_amount_fen=30_000)
    request_id = driven["request_id"]
    created = await _create_payment(world, request_id)
    assert created.status_code == 201, created.text
    payment_id = created.json()["payment"]["id"]
    version = await _version(request_id)

    response = await _pay(world, payment_id, version)
    assert response.status_code == 422, response.text
    message = response.json()["error"]["message"]
    assert "三单匹配未通过" in message
    assert "6000" in message, "要说清差多少"
    assert "5000" in message, "要说清容差是多少"

    # 失败不留半截状态：主单仍 INVOICED、付款单仍 PENDING、预算没动
    assert (await _version(request_id)) == version
    assert world.budget_id is not None
    total, reserved, spent = await _budget_numbers(world.budget_id)
    assert (total, reserved, spent) == (BUDGET_AMOUNT_FEN, REQUEST_AMOUNT_FEN, 0)
    async with SessionFactory() as session:
        status_after = (
            await session.scalars(
                select(PaymentRecord.status).where(PaymentRecord.id == uuid.UUID(payment_id))
            )
        ).one()
    assert status_after == "PENDING", "匹配没过不该把付款单标成已付"


async def test_stale_payment_amount_is_refused_after_invoice_correction(
    world: World,
) -> None:
    driven = await _drive_to_invoiced(world, invoice_amount_fen=30_000)
    request_id = driven["request_id"]
    supplier_id = driven["supplier"]["id"]
    old = await _create_payment(world, request_id)
    assert old.status_code == 201, old.text
    old_payment_id = old.json()["payment"]["id"]

    blocked = await _pay(world, old_payment_id, await _version(request_id))
    assert blocked.status_code == 422, blocked.text
    assert blocked.json()["error"]["code"] == "MATCH_FAILED"

    invoices = (await world.finance.get(f"/api/v1/requests/{request_id}/invoices")).json()
    voided = await world.finance.post(
        f"/api/v1/invoices/{invoices[0]['id']}/void",
        json={"reason": "金额录错"},
    )
    assert voided.status_code == 200, voided.text

    replacement = await world.finance.post(
        f"/api/v1/requests/{request_id}/invoices",
        json={
            "supplier_id": supplier_id,
            "invoice_no": _code("INV-CORRECT"),
            "amount_fen": ORDER_AMOUNT_FEN,
            "tax_amount_fen": 0,
            "issued_on": None,
            "attachment_id": None,
            "version": await _version(request_id),
        },
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert replacement.status_code == 201, replacement.text

    before = await _budget_numbers(world.budget_id)  # type: ignore[arg-type]
    stale = await _pay(world, old_payment_id, await _version(request_id))
    assert stale.status_code == 409, stale.text
    assert stale.json()["error"]["code"] == "PAYMENT_AMOUNT_STALE"
    assert (await _budget_numbers(world.budget_id)) == before  # type: ignore[arg-type]

    failed = await world.finance.post(
        f"/api/v1/payments/{old_payment_id}/fail",
        json={"reason": "付款金额已过期，重新建单"},
    )
    assert failed.status_code == 200, failed.text

    fresh = await _create_payment(world, request_id)
    assert fresh.status_code == 201, fresh.text
    assert fresh.json()["payment"]["attempt_no"] == 2
    paid = await _pay(
        world,
        fresh.json()["payment"]["id"],
        await _version(request_id),
    )
    assert paid.status_code == 200, paid.text
    assert paid.json()["amount_fen"] == ORDER_AMOUNT_FEN


async def test_two_finance_users_paying_at_once_only_one_wins(world: World) -> None:
    """**验收：两个人同时点"付款"，只有一个成功，另一个 409；`amount_spent` 只增加一次。**

    ============================ 这条为什么必须用真并发 ============================
    顺序调用的话，第二个请求会被"付款单不是 PENDING"挡住 ——
    那验证的是"第二次调用会失败"，而**不是**"两个请求同时到达时只有一个赢"。
    并发下的正确性来自 `UPDATE ... WHERE status='PENDING'` 的 `rowcount` 判定
    （条件更新），而不是来自"先查了一下发现它不是 PENDING"。

    ⚠️ 两个请求用**不同的幂等键**：同键的话第二个会被幂等层拦成"重放"，
    于是测不到条件更新那一层。
    """
    driven = await _drive_to_invoiced(world)
    request_id = driven["request_id"]
    created = await _create_payment(world, request_id)
    payment_id = created.json()["payment"]["id"]
    version = await _version(request_id)

    first, second = await asyncio.gather(
        _pay(world, payment_id, version, client=world.finance),
        _pay(world, payment_id, version, client=world.finance2),
    )
    codes = sorted([first.status_code, second.status_code])
    assert codes == [200, 409], f"应当一胜一败，实际 {codes}：{first.text} / {second.text}"

    assert world.budget_id is not None
    total, reserved, spent = await _budget_numbers(world.budget_id)
    assert spent == ORDER_AMOUNT_FEN, "**amount_spent 只能增加一次**"
    assert reserved == 0
    assert total == BUDGET_AMOUNT_FEN

    spend_rows = [row for row in await _transactions(request_id) if row[0] == TX_SPEND]
    assert len(spend_rows) == 1, f"SPEND 流水只能有一条，实际 {spend_rows}"


async def test_awarding_over_request_amount_is_422(world: World) -> None:
    """**验收：成交金额超申请审批金额 → 定标时就 422（AWARD_OVER_REQUEST_AMOUNT）。**

    旧口径是"定标放行、付款时才 422 BUDGET_SETTLE_OVER_RESERVED"—— 但
    SOURCING→AWARDED 没有回边，定标不可撤回，超出的单子会永远卡死在
    INVOICED 且没有追加预算或重审批的路径（2026-12-20 审查）。
    现在定标/下单/登记发票三处用同一纯函数提前阻断。

    场景：申请 12 × 50,000 = 600,000，成交单价 60,000 → 订单 720,000 超申请。
    付款处的 `settle()` 守卫保留为兜底；"超预留必拒"的纯函数语义由
    test_budget_policy 的 `test_settlement_refuses_to_pay_more_than_reserved` 覆盖。
    """
    draft = await world.requester.post(
        "/api/v1/requests",
        json={"category_id": world.category["id"], "title": "超申请定标"},
    )
    body = draft.json()
    world.requests.append(uuid.UUID(body["id"]))
    items = await world.requester.put(
        f"/api/v1/requests/{body['id']}/items",
        json={
            "version": body["version"],
            "items": [
                {"name": "A4 复印纸", "quantity": 10, "unit": "包", "unit_price_fen": ITEM_UNIT_PRICE_FEN},
                {"name": "订书机", "quantity": 2, "unit": "台", "unit_price_fen": ITEM_UNIT_PRICE_FEN},
            ],
        },
    )
    assert items.status_code == 200, items.text
    submitted = await world.requester.post(
        f"/api/v1/requests/{body['id']}/submit",
        json={"version": items.json()["version"]},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert submitted.status_code == 200, submitted.text
    await _approve_my_level(world.manager, body["id"])
    await _approve_my_level(world.head, body["id"])

    supplier = await world.add_supplier()
    quoted = await world.procurement.post(
        f"/api/v1/requests/{body['id']}/quotations",
        json={"supplier_id": supplier["id"], "amount_fen": 60_000},
    )
    assert quoted.status_code == 201, quoted.text

    version = await _version(body["id"])
    awarded = await world.procurement.post(
        f"/api/v1/requests/{body['id']}/award",
        json={"supplier_id": supplier["id"], "version": version},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert awarded.status_code == 422, awarded.text
    assert awarded.json()["error"]["code"] == "AWARD_OVER_REQUEST_AMOUNT"

    # 整链回滚：主单停在 SOURCING、报价保留（修正后可重新定标）。
    # 预算只有**提交时认领的那笔预留**（600,000），定标失败没有动它：
    # 已预留 = 申请金额、已花 = 0。
    detail = await world.procurement.get(f"/api/v1/requests/{body['id']}")
    assert detail.json()["request"]["status"] == "SOURCING"
    assert world.budget_id is not None
    assert await _budget_numbers(world.budget_id) == (
        BUDGET_AMOUNT_FEN,
        REQUEST_AMOUNT_FEN,
        0,
    )


async def test_registering_invoice_over_request_amount_is_422(world: World) -> None:
    """**验收：有效发票合计超申请审批金额 → 登记时就 422（INVOICE_OVER_REQUEST_AMOUNT）。**

    三单匹配的容差允许发票高于订单；订单顶格等于申请金额时，高出的容差
    会在付款时 422 卡死 —— 所以登记时就按申请金额拦（作废票不计入合计）。
    """
    driven = await _drive_to_invoiced(world)
    request_id = driven["request_id"]
    version = await _version(request_id)
    supplier_id = driven["supplier"]["id"]

    added = await world.finance.post(
        f"/api/v1/requests/{request_id}/invoices",
        json={
            "supplier_id": supplier_id,
            "invoice_no": "OVER-REQUEST-1",
            "amount_fen": 700_000,
            "tax_amount_fen": 0,
            "version": version,
        },
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert added.status_code == 422, added.text
    assert added.json()["error"]["code"] == "INVOICE_OVER_REQUEST_AMOUNT"


async def test_pay_replay_with_same_key_returns_the_first_response(world: World) -> None:
    """同键重放付款 → 逐字节相同的响应（网络超时后重试不该看到 409）。"""
    driven = await _drive_to_invoiced(world)
    request_id = driven["request_id"]
    created = await _create_payment(world, request_id)
    payment_id = created.json()["payment"]["id"]
    version = await _version(request_id)
    key = uuid.uuid4().hex

    first = await _pay(world, payment_id, version, key=key)
    assert first.status_code == 200, first.text
    replay = await _pay(world, payment_id, version, key=key)
    assert replay.status_code == 200, replay.text
    assert replay.json() == first.json()


async def test_second_pay_with_another_key_is_409(world: World) -> None:
    """换一把键再付一次 → **409**（条件更新那一层，不是幂等层）。"""
    driven = await _drive_to_invoiced(world)
    request_id = driven["request_id"]
    created = await _create_payment(world, request_id)
    payment_id = created.json()["payment"]["id"]
    version = await _version(request_id)

    assert (await _pay(world, payment_id, version)).status_code == 200
    again = await _pay(world, payment_id, version)
    assert again.status_code in (409, 422), again.text


async def test_pay_with_stale_version_is_409(world: World) -> None:
    """版本过期 → **409**（乐观锁，与全项目同一条纪律）。"""
    driven = await _drive_to_invoiced(world)
    request_id = driven["request_id"]
    created = await _create_payment(world, request_id)
    payment_id = created.json()["payment"]["id"]
    version = await _version(request_id)

    response = await _pay(world, payment_id, version - 1)
    assert response.status_code == 409, response.text


async def test_pay_requires_finance_role(world: World) -> None:
    """采购执行付款 → **403**。"""
    driven = await _drive_to_invoiced(world)
    request_id = driven["request_id"]
    created = await _create_payment(world, request_id)
    payment_id = created.json()["payment"]["id"]
    version = await _version(request_id)

    response = await _pay(world, payment_id, version, client=world.procurement)
    assert response.status_code == 403, response.text


# ================================================================ 3. FAILED 与重新发起


async def test_failed_payment_allows_a_new_attempt(world: World) -> None:
    """**`FAILED` 之后允许重新发起** —— 这正是部分唯一索引要解决的问题。

    普通 `UNIQUE(request_id)` 会让这里的第二次创建撞唯一约束，
    于是"保留痕迹、允许重新发起"这条规则**根本执行不了**。
    """
    driven = await _drive_to_invoiced(world)
    request_id = driven["request_id"]
    first = await _create_payment(world, request_id)
    assert first.status_code == 201, first.text
    payment_id = first.json()["payment"]["id"]

    failed = await world.finance.post(
        f"/api/v1/payments/{payment_id}/fail", json={"reason": "银行退回：账号不符"}
    )
    assert failed.status_code == 200, failed.text
    assert failed.json()["payment"]["status"] == "FAILED"
    assert failed.json()["payment"]["failure_reason"] == "银行退回：账号不符"
    assert failed.json()["request_status"] == RequestStatus.INVOICED.value, "主单不动"

    # 重新发起（第二次尝试）
    second = await _create_payment(world, request_id)
    assert second.status_code == 201, second.text
    assert second.json()["payment"]["attempt_no"] == 2, "尝试号要递增，界面才说得出第几次"
    assert second.json()["payment"]["id"] != payment_id

    # 列表里两条都在（失败那条不能消失）
    listed = (await world.finance.get(f"/api/v1/requests/{request_id}/payments")).json()
    assert [row["status"] for row in listed] == ["FAILED", "PENDING"]

    # 第二次可以正常付成功
    version = await _version(request_id)
    paid = await _pay(world, second.json()["payment"]["id"], version)
    assert paid.status_code == 200, paid.text
    assert paid.json()["request_status"] == RequestStatus.PAID.value


async def test_only_one_active_payment_at_a_time(world: World) -> None:
    """有 `PENDING` 在的时候再建一张 → 409（部分唯一索引挡住"两张有效"）。"""
    driven = await _drive_to_invoiced(world)
    request_id = driven["request_id"]
    assert (await _create_payment(world, request_id)).status_code == 201
    assert (await _create_payment(world, request_id)).status_code == 409


async def test_fail_is_refused_when_not_pending(world: World) -> None:
    """已付款的付款单再标失败 → **409**。"""
    driven = await _drive_to_invoiced(world)
    request_id = driven["request_id"]
    created = await _create_payment(world, request_id)
    payment_id = created.json()["payment"]["id"]
    version = await _version(request_id)
    assert (await _pay(world, payment_id, version)).status_code == 200

    response = await world.finance.post(
        f"/api/v1/payments/{payment_id}/fail", json={"reason": "手滑"}
    )
    assert response.status_code == 409, response.text


async def test_failed_payment_does_not_release_the_budget(world: World) -> None:
    """标记失败**不动预算**：钱没出去，预留就还留着。

    这条挡的是"把失败也当成结算"：那样预留会被释放，而货还在、
    下次重新发起时预算已经不在自己名下了 —— 账就乱了。
    """
    driven = await _drive_to_invoiced(world)
    request_id = driven["request_id"]
    created = await _create_payment(world, request_id)
    payment_id = created.json()["payment"]["id"]

    before = await _budget_numbers(world.budget_id)  # type: ignore[arg-type]
    response = await world.finance.post(
        f"/api/v1/payments/{payment_id}/fail", json={"reason": "通道超时"}
    )
    assert response.status_code == 200, response.text
    assert (await _budget_numbers(world.budget_id)) == before  # type: ignore[arg-type]
    assert await _transactions(request_id) == [("RESERVE", REQUEST_AMOUNT_FEN)], (
        "失败不该写任何预算流水"
    )


# ================================================================ 4. 归档


async def test_close_moves_request_to_closed(world: World) -> None:
    """归档：`PAID → CLOSED`（终态），并写事件。"""
    driven = await _drive_to_invoiced(world)
    request_id = driven["request_id"]
    created = await _create_payment(world, request_id)
    payment_id = created.json()["payment"]["id"]
    version = await _version(request_id)
    assert (await _pay(world, payment_id, version)).status_code == 200

    version = await _version(request_id)
    response = await _close(world, request_id, version)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == RequestStatus.CLOSED.value

    timeline = (await world.requester.get(f"/api/v1/requests/{request_id}/timeline")).json()
    last = timeline["events"][-1]
    assert last["event_type"] == "REQUEST_CLOSED"
    assert last["from_status"] == RequestStatus.PAID.value
    assert last["to_status"] == RequestStatus.CLOSED.value


async def test_close_before_paid_is_refused(world: World) -> None:
    """还没付款就归档 → **409**。"""
    driven = await _drive_to_invoiced(world)
    version = await _version(driven["request_id"])
    response = await _close(world, driven["request_id"], version)
    assert response.status_code == 409, response.text
    assert "不能归档" in response.json()["error"]["message"]


async def test_closed_request_is_terminal(world: World) -> None:
    """归档之后不能再次归档（终态没有出口）。"""
    driven = await _drive_to_invoiced(world)
    request_id = driven["request_id"]
    created = await _create_payment(world, request_id)
    payment_id = created.json()["payment"]["id"]
    version = await _version(request_id)
    assert (await _pay(world, payment_id, version)).status_code == 200

    version = await _version(request_id)
    assert (await _close(world, request_id, version)).status_code == 200

    version = await _version(request_id)
    again = await _close(world, request_id, version)
    assert again.status_code == 409, again.text


async def test_closed_request_leaves_the_payment_queue(world: World) -> None:
    """归档之后不再出现在待付款队列里（队列按状态过滤）。"""
    driven = await _drive_to_invoiced(world)
    request_id = driven["request_id"]
    queue_before = (await world.finance.get("/api/v1/payments/queue")).json()
    assert request_id in [item["id"] for item in queue_before["items"]]

    created = await _create_payment(world, request_id)
    payment_id = created.json()["payment"]["id"]
    version = await _version(request_id)
    assert (await _pay(world, payment_id, version)).status_code == 200
    version = await _version(request_id)
    assert (await _close(world, request_id, version)).status_code == 200

    queue_after = (await world.finance.get("/api/v1/payments/queue")).json()
    assert request_id not in [item["id"] for item in queue_after["items"]]


# ================================================================ 5. 历史单据（budget_id 为 NULL）


async def test_pay_without_a_budget_still_works_and_writes_no_budget_rows(
    world: World,
) -> None:
    """**`budget_id` 为 NULL 的历史单据也能付款，但不写任何预算流水。**

    ============================ 这条路径为什么必须有一个用例 ============================
    `budget_id` 是 **M7 加上的**：M7 之前提交的单据没有它，也就没有预留。
    付款时 `pay` 里对 `budget_id is None` 的处理是**不报错**、按"这笔钱不走预算"继续
    （与 M7 的 `_release_all` 同一口径）。那条分支**只有这一种构造方式能走到** ——
    正常链路必带预算，所以不特意造一张没有预算的单子，它就永远不会被执行。

    一个"永远不被执行的分支"风险最大：它既不报错、也没人验证，
    将来重构时很容易被顺手改成 `raise`（那就把历史单据全部堵死在付款这一步），
    或者被改成"照常扣预算"（那就去动一条不属于这张单子的预算）。

    ⚠️ **它不是在认可"跳过预算是好事"**，它钉的是**现状**：
    历史单据必须付得出去，而且**不能**因此去写别人的预算流水。
    代价是"这笔钱没走预算"在账上没有任何痕迹 ——
    那条留痕的账记在 `Development progress.md` 的真债里。
    """
    driven = await _drive_to_invoiced(world)
    request_id = driven["request_id"]
    assert world.budget_id is not None

    # 造出"没有预算"的历史单据：预留流水**不删**（只追加的纪律），
    # 只把主单上的 `budget_id` 置空 —— 那正是 M7 之前提交的单据的样子。
    async with SessionFactory() as session:
        record = await session.get(PurchaseRequestRecord, uuid.UUID(request_id))
        assert record is not None
        record.budget_id = None
        await session.commit()

    created = await _create_payment(world, request_id)
    assert created.status_code == 201, created.text
    payment_id = created.json()["payment"]["id"]
    version = await _version(request_id)

    response = await _pay(world, payment_id, version)
    assert response.status_code == 200, (
        f"没有预算的历史单据必须付得出去，实际 {response.status_code}：{response.text}"
    )
    body = response.json()
    assert body["request_status"] == RequestStatus.PAID.value
    assert body["amount_fen"] == ORDER_AMOUNT_FEN, "实付金额照常记录"
    assert body["released_fen"] == 0, "没有预算就没有可释放的差额"

    # **不写任何预算流水**：不能去动那条不属于它的预算。
    # （留在这里的那条 RESERVE 是提交时写的，与 `budget_id` 是否还在无关。）
    assert await _transactions(request_id) == [("RESERVE", REQUEST_AMOUNT_FEN)]

    # 预算三个数**一个都不许变**
    assert await _budget_numbers(world.budget_id) == (
        BUDGET_AMOUNT_FEN,
        REQUEST_AMOUNT_FEN,
        0,
    ), "别人的预算不能被这张无预算单据动到"

    # 付款单上仍然写着实付金额（钱确实付了，只是没走预算）
    async with SessionFactory() as session:
        paid_amount = (
            await session.scalars(
                select(PaymentRecord.amount).where(
                    PaymentRecord.id == uuid.UUID(payment_id)
                )
            )
        ).one()
    assert int(paid_amount) == ORDER_AMOUNT_FEN


# ================================================================ 6. 全链路


async def test_full_chain_from_draft_to_closed(world: World) -> None:
    """**验收：走通一笔完整流程：申请 → 审批 → 询价 → 定标 → 订单 → 收货 → 发票 → 付款 → 归档。**

    `_drive_to_invoiced` 已经跑完了前八段，这里补最后两段，
    并逐个断言主单状态确实是沿着状态机一路走过来的。
    """
    driven = await _drive_to_invoiced(world)
    request_id = driven["request_id"]
    assert world.budget_id is not None

    detail = (await world.requester.get(f"/api/v1/requests/{request_id}")).json()
    assert detail["request"]["status"] == RequestStatus.INVOICED.value

    # 事件链要覆盖从提交到收票的全过程。
    # 口径①（2026-12-21）：登记报价（QUOTATION_ADDED）对申请人整条隐藏，
    # 所以全链断言走采购（商业角色）的时间线；申请人那一侧断言可见链不含它。
    events = [
        event["event_type"]
        for event in (
            await world.procurement.get(f"/api/v1/requests/{request_id}/timeline")
        ).json()["events"]
    ]
    for expected in (
        "REQUEST_SUBMITTED",
        "QUOTATION_ADDED",
        "QUOTATION_AWARDED",
        "ORDER_PLACED",
        "GOODS_RECEIVED",
        "INVOICE_ADDED",
    ):
        assert expected in events, f"事件链缺少 {expected}：{events}"

    requester_events = [
        event["event_type"]
        for event in (
            await world.requester.get(f"/api/v1/requests/{request_id}/timeline")
        ).json()["events"]
    ]
    assert "QUOTATION_ADDED" not in requester_events, (
        "登记报价事件对申请人必须整条隐藏（口径①）"
    )
    assert "QUOTATION_AWARDED" in requester_events, "申请人保留定标事件（成交价可见）"

    created = await _create_payment(world, request_id)
    assert created.status_code == 201, created.text
    version = await _version(request_id)
    assert (await _pay(world, created.json()["payment"]["id"], version)).status_code == 200

    version = await _version(request_id)
    closed = await _close(world, request_id, version)
    assert closed.status_code == 200, closed.text
    assert closed.json()["status"] == RequestStatus.CLOSED.value

    # 钱最终落定：总额不变、预留归零、已花 = 实付
    total, reserved, spent = await _budget_numbers(world.budget_id)
    assert (total, reserved, spent) == (BUDGET_AMOUNT_FEN, 0, ORDER_AMOUNT_FEN)

    # 完整流水：RESERVE(申请金额) → SPEND(实付) → RELEASE(差额)
    assert await _transactions(request_id) == [
        ("RESERVE", REQUEST_AMOUNT_FEN),
        (TX_SPEND, ORDER_AMOUNT_FEN),
        (TX_RELEASE, REQUEST_AMOUNT_FEN - ORDER_AMOUNT_FEN),
    ]


# ================================================================ 7. 退款冲正（M16 / 16.2）


async def _drive_to_paid(world: World) -> dict:
    """造到"已付款"：`_drive_to_invoiced` → 建付款单 → 付款成功。"""
    driven = await _drive_to_invoiced(world)
    created = await _create_payment(world, driven["request_id"])
    assert created.status_code == 201, created.text
    version = await _version(driven["request_id"])
    paid = await _pay(world, created.json()["payment"]["id"], version)
    assert paid.status_code == 200, paid.text
    return {**driven, "payment_id": created.json()["payment"]["id"]}


async def _refund(
    world: World,
    payment_id: str,
    amount_fen: int,
    *,
    reason: str | None = "供应商退回部分货款",
    idempotency_key: str | None = None,
    omit_idempotency_key: bool = False,
    client: AsyncClient | None = None,
):
    headers = (
        {}
        if omit_idempotency_key
        else {"Idempotency-Key": idempotency_key or uuid.uuid4().hex}
    )
    return await (client or world.finance).post(
        f"/api/v1/payments/{payment_id}/refunds",
        headers=headers,
        json={"amount_fen": amount_fen, "reason": reason},
    )


async def _refund_count(payment_id: str) -> int:
    async with SessionFactory() as session:
        return int(
            (
                await session.scalars(
                    select(func.count(PaymentRefundRecord.id)).where(
                        PaymentRefundRecord.payment_id == uuid.UUID(payment_id)
                    )
                )
            ).one()
        )


async def test_refund_requires_idempotency_key(world: World) -> None:
    driven = await _drive_to_paid(world)

    response = await _refund(
        world,
        driven["payment_id"],
        4_000,
        omit_idempotency_key=True,
    )

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "IDEMPOTENCY_KEY_REQUIRED"
    detail = (await world.finance.get(f"/api/v1/payments/{driven['payment_id']}")).json()
    assert detail["refunded_fen"] == 0


async def test_same_refund_key_replays_without_another_refund(world: World) -> None:
    driven = await _drive_to_paid(world)
    key = uuid.uuid4().hex

    first = await _refund(world, driven["payment_id"], 4_000, idempotency_key=key)
    second = await _refund(world, driven["payment_id"], 4_000, idempotency_key=key)

    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text
    assert second.json() == first.json()
    assert await _refund_count(driven["payment_id"]) == 1
    assert (TX_REFUND, 4_000) in await _transactions(driven["request_id"])


async def test_same_refund_key_with_different_payload_is_409(world: World) -> None:
    driven = await _drive_to_paid(world)
    key = uuid.uuid4().hex

    first = await _refund(world, driven["payment_id"], 4_000, idempotency_key=key)
    conflict = await _refund(world, driven["payment_id"], 3_000, idempotency_key=key)

    assert first.status_code == 201, first.text
    assert conflict.status_code == 409, conflict.text
    detail = (await world.finance.get(f"/api/v1/payments/{driven['payment_id']}")).json()
    assert detail["refunded_fen"] == 4_000


async def test_different_refund_keys_allow_independent_partial_refunds(world: World) -> None:
    driven = await _drive_to_paid(world)

    first = await _refund(world, driven["payment_id"], 4_000)
    second = await _refund(world, driven["payment_id"], 3_000)

    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text
    assert await _refund_count(driven["payment_id"]) == 2
    detail = (await world.finance.get(f"/api/v1/payments/{driven['payment_id']}")).json()
    assert detail["refunded_fen"] == 7_000


async def test_concurrent_same_refund_key_executes_once(world: World) -> None:
    driven = await _drive_to_paid(world)
    key = uuid.uuid4().hex

    responses = await asyncio.gather(
        _refund(world, driven["payment_id"], 4_000, idempotency_key=key),
        _refund(world, driven["payment_id"], 4_000, idempotency_key=key),
    )
    assert sorted(response.status_code for response in responses) == [201, 409]

    replay = await _refund(world, driven["payment_id"], 4_000, idempotency_key=key)
    assert replay.status_code == 201, replay.text
    assert await _refund_count(driven["payment_id"]) == 1
    detail = (await world.finance.get(f"/api/v1/payments/{driven['payment_id']}")).json()
    assert detail["refunded_fen"] == 4_000


async def test_refund_business_rolls_back_when_idempotency_completion_fails(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    driven = await _drive_to_paid(world)
    _, _, spent_before = await _budget_numbers(world.budget_id)

    async def fail_complete(*_args, **_kwargs) -> None:
        raise RuntimeError("simulated idempotency completion failure")

    monkeypatch.setattr(IdempotencyRepository, "complete", fail_complete)

    with pytest.raises(RuntimeError, match="simulated idempotency completion failure"):
        await _refund(world, driven["payment_id"], 4_000)

    detail = (await world.finance.get(f"/api/v1/payments/{driven['payment_id']}")).json()
    assert detail["refunded_fen"] == 0
    assert await _refund_count(driven["payment_id"]) == 0
    _, _, spent_after = await _budget_numbers(world.budget_id)
    assert spent_after == spent_before


async def test_partial_refund_keeps_paid_and_credits_the_budget(world: World) -> None:
    """**验收：部分退款 —— 状态仍是 `PAID`，累计已退增加，预算已花减少，写一条 REFUND 流水。**

    三条断言分别对应三个"不说就会错"的事实：

        状态仍是 PAID        部分退款不等于没付过；标成 REFUNDED 会让人以为还能退的额度没了
        `refunded_fen` 累加  界面的"可退余额"靠它算，少一次累加就是超退的入口
        `amount_spent` 减少  只改付款单不改预算，"本月已花"会永远虚高
    """
    driven = await _drive_to_paid(world)
    request_id = driven["request_id"]
    assert world.budget_id is not None
    _, _, spent_after_pay = await _budget_numbers(world.budget_id)
    assert spent_after_pay == ORDER_AMOUNT_FEN

    partial = 9_000
    response = await _refund(world, driven["payment_id"], partial)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["payment"]["status"] == "PAID", "部分退款后仍是已付款"
    assert body["payment"]["refunded_fen"] == partial
    assert body["refundable_fen"] == ORDER_AMOUNT_FEN - partial
    assert body["request_status"] == RequestStatus.PAID.value

    total, reserved, spent = await _budget_numbers(world.budget_id)
    assert total == BUDGET_AMOUNT_FEN, "总额不变"
    assert reserved == 0, "退款不退回预留 —— 那一段早在结算时结清了"
    assert spent == ORDER_AMOUNT_FEN - partial, "已花按退款额减少"

    assert (TX_REFUND, partial) in await _transactions(request_id)


async def test_full_refund_marks_refunded_and_further_refund_is_409(world: World) -> None:
    """**验收：全退 —— 状态转 `REFUNDED`、可退余额归零；此后再退是 409。**"""
    driven = await _drive_to_paid(world)
    payment_id = driven["payment_id"]

    first = await _refund(world, payment_id, 10_000)
    assert first.status_code == 201, first.text

    rest = ORDER_AMOUNT_FEN - 10_000
    response = await _refund(world, payment_id, rest)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["payment"]["status"] == PAYMENT_REFUNDED
    assert body["payment"]["refunded_fen"] == ORDER_AMOUNT_FEN
    assert body["refundable_fen"] == 0

    again = await _refund(world, payment_id, 1)
    assert again.status_code == 409, again.text


async def test_over_refund_is_refused_with_a_named_code(world: World) -> None:
    """**验收：退超 —— 422 且 `code == "REFUND_EXCEEDS_PAID"`（不是笼统的 422）。**

    这条用例盯的是"报错要指得准"：只说"金额不合法"，财务会以为是填错了数字
    而反复重试；说"超过可退余额"，他才知道该去核对流水。
    """
    driven = await _drive_to_paid(world)
    payment_id = driven["payment_id"]
    assert (await _refund(world, payment_id, 4_000)).status_code == 201

    response = await _refund(world, payment_id, ORDER_AMOUNT_FEN)
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "REFUND_EXCEEDS_PAID"

    # 被拒之后账没动：累计仍是那 4000
    detail = (await world.finance.get(f"/api/v1/payments/{payment_id}")).json()
    assert detail["refunded_fen"] == 4_000


async def test_refund_is_refused_after_archive(world: World) -> None:
    """**归档（CLOSED）后不再接受退款**：终态资金不可再动（B 组①口径）。

    退款守卫在主单行锁**之后**判 CLOSED —— 与付款/作废/纠错共用同一把锁，
    "退款读到 PAID、归档先提交"的竞态由锁收口；这条验收锁后判定的行为。
    """
    driven = await _drive_to_paid(world)
    closed = await world.finance.post(
        f"/api/v1/requests/{driven['request_id']}/close",
        json={"version": await _version(driven["request_id"])},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert closed.status_code == 200, closed.text

    response = await _refund(world, driven["payment_id"], 4_000)
    assert response.status_code == 409, response.text
    assert "已归档" in response.json()["error"]["message"]

    # 账没动：没有退款记录，付款单也没被冲正
    assert await _refund_count(driven["payment_id"]) == 0


async def test_refund_requires_finance_role(world: World) -> None:
    """**验收：非 FINANCE 403**（退款动的是钱，与付款同一档权限）。"""
    driven = await _drive_to_paid(world)
    response = await _refund(
        world, driven["payment_id"], 1_000, client=world.requester
    )
    assert response.status_code == 403, response.text


# ================================================================ 付款的幂等原子性（H-006）


async def _payment_rows(request_id: str) -> int:
    async with SessionFactory() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(PaymentRecord)
            .where(PaymentRecord.request_id == uuid.UUID(request_id))
        )
    return int(count or 0)


async def test_create_payment_rolls_back_when_idempotency_completion_fails(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """**验收：幂等完成写入失败 → 付款单与事件一起回滚；同键重试可成功。**

    这条用例直接撞 H-006 要关的窗口：业务已 flush、`COMPLETED` 还没写。
    旧实现（`run`）先提交业务再回填，崩溃后重试会多建一张付款单；
    改成 `run_atomic` 后，两件事只有一次提交机会。
    """
    driven = await _drive_to_invoiced(world)
    request_id = driven["request_id"]
    key = uuid.uuid4().hex

    calls = 0
    original = IdempotencyRepository.complete

    async def fail_once(self, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("simulated idempotency completion failure")
        return await original(self, **kwargs)

    monkeypatch.setattr(IdempotencyRepository, "complete", fail_once)

    with pytest.raises(RuntimeError, match="simulated idempotency completion failure"):
        await _create_payment(world, request_id, key=key)

    assert await _payment_rows(request_id) == 0, "业务必须随幂等完成失败一起回滚"
    async with SessionFactory() as session:
        event_types = list(
            await session.scalars(
                select(RequestEventRecord.event_type).where(
                    RequestEventRecord.request_id == uuid.UUID(request_id)
                )
            )
        )
    assert "PAYMENT_CREATED" not in event_types

    retry = await _create_payment(world, request_id, key=key)
    assert retry.status_code == 201, retry.text
    assert await _payment_rows(request_id) == 1


async def test_create_payment_same_key_replays_without_second_row(world: World) -> None:
    """**同键重放返回第一次的结果，库里只有一张付款单。**"""
    driven = await _drive_to_invoiced(world)
    request_id = driven["request_id"]
    key = uuid.uuid4().hex

    first = await _create_payment(world, request_id, key=key)
    second = await _create_payment(world, request_id, key=key)

    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text
    assert first.json()["payment"]["id"] == second.json()["payment"]["id"]
    assert await _payment_rows(request_id) == 1


async def test_concurrent_same_payment_key_creates_once(world: World) -> None:
    """**同键并发：一个 201、一个 409；重放 201；最终只有一张付款单。**"""
    driven = await _drive_to_invoiced(world)
    request_id = driven["request_id"]
    key = uuid.uuid4().hex

    responses = await asyncio.gather(
        _create_payment(world, request_id, key=key),
        _create_payment(world, request_id, key=key),
    )
    assert sorted(response.status_code for response in responses) == [201, 409]

    replay = await _create_payment(world, request_id, key=key)
    assert replay.status_code == 201, replay.text
    assert await _payment_rows(request_id) == 1


async def _six_computer_case_to_received(world: World, label: str) -> dict:
    """计划中的六台电脑案例：3 家报价、非最低价定标、下单并整单收货。"""
    assert world.budget_id is not None
    async with SessionFactory() as session:
        await session.execute(
            update(BudgetRecord)
            .where(BudgetRecord.id == world.budget_id)
            .values(
                amount_total=20_000_000,
                version=BudgetRecord.version + 1,
            )
            .execution_options(synchronize_session=False)
        )
        await session.commit()

    draft = await world.requester.post(
        "/api/v1/requests",
        json={
            "category_id": world.category["id"],
            "title": f"六台电脑-{label}",
            "needed_on": "2026-12-20",
            "form_data": {},
        },
    )
    assert draft.status_code == 201, draft.text
    request = draft.json()
    world.requests.append(uuid.UUID(request["id"]))

    items = await world.requester.put(
        f"/api/v1/requests/{request['id']}/items",
        json={
            "version": request["version"],
            "items": [
                {
                    "name": "笔记本电脑",
                    "spec": "i7/32G",
                    "quantity": 6,
                    "unit": "台",
                    "unit_price_fen": 1_000_000,
                }
            ],
        },
    )
    assert items.status_code == 200, items.text
    submitted = await world.requester.post(
        f"/api/v1/requests/{request['id']}/submit",
        json={"version": items.json()["version"]},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert submitted.status_code == 200, submitted.text
    await _approve_my_level(world.manager, request["id"])
    await _approve_my_level(world.head, request["id"])

    suppliers = [await world.add_supplier(f"{label}-{index}") for index in range(3)]
    for supplier, unit_price in zip(
        suppliers, [983_500, 966_800, 950_000], strict=True
    ):
        quoted = await world.procurement.post(
            f"/api/v1/requests/{request['id']}/quotations",
            json={"supplier_id": supplier["id"], "amount_fen": unit_price},
        )
        assert quoted.status_code == 201, quoted.text

    awarded = await world.procurement.post(
        f"/api/v1/requests/{request['id']}/award",
        json={
            "supplier_id": suppliers[1]["id"],
            "version": await _version(request["id"]),
            "selection_reason": "交付周期与质保更符合需求。",
        },
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert awarded.status_code == 200, awarded.text
    assert awarded.json()["deal_unit_price_fen"] == 966_800

    placed = await world.procurement.post(
        f"/api/v1/requests/{request['id']}/orders",
        json={"version": await _version(request["id"]), "promised_on": "2026-12-15"},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert placed.status_code == 201, placed.text
    assert placed.json()["order"]["amount_fen"] == 5_800_800
    assert placed.json()["lines"][0]["unit"] == "台"

    received = await world.receiver.post(
        f"/api/v1/requests/{request['id']}/receipts",
        json={
            "accepted": {
                placed.json()["lines"][0]["id"]: 6,
            },
            "note": "六台全部验收",
            "version": await _version(request["id"]),
        },
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert received.status_code == 201, received.text
    return {
        "request_id": request["id"],
        "supplier_id": suppliers[1]["id"],
        "order": placed.json()["order"],
    }


async def test_six_computer_normal_chain(world: World) -> None:
    case = await _six_computer_case_to_received(world, "正常")
    request_id = case["request_id"]
    invoice = await world.finance.post(
        f"/api/v1/requests/{request_id}/invoices",
        json={
            "supplier_id": case["supplier_id"],
            "invoice_no": _code("INV-NORMAL"),
            "amount_fen": 5_750_000,
            "tax_amount_fen": 0,
            "issued_on": None,
            "attachment_id": None,
            "version": await _version(request_id),
        },
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert invoice.status_code == 201, invoice.text

    payment = await _create_payment(world, request_id)
    assert payment.status_code == 201, payment.text
    paid = await _pay(
        world, payment.json()["payment"]["id"], await _version(request_id)
    )
    assert paid.status_code == 200, paid.text
    assert paid.json()["amount_fen"] == 5_750_000
    assert paid.json()["released_fen"] == 250_000

    evidence = (
        await world.finance.get(f"/api/v1/requests/{request_id}/control-evidence")
    ).json()
    assert evidence["schema_version"] == "1.1"
    assert evidence["record"]["sourcing"]["data"]["selected"]["selection_reason"] == (
        "交付周期与质保更符合需求。"
    )
    assert evidence["record"]["fulfillment"]["data"]["order"]["amount_fen"] == 5_800_800
    assert evidence["record"]["fulfillment"]["data"]["order"]["promised_on"] == "2026-12-15"
    assert evidence["record"]["fulfillment"]["data"]["lines"][0]["unit"] == "台"


async def test_six_computer_invoice_correction_chain(world: World) -> None:
    case = await _six_computer_case_to_received(world, "异常")
    request_id = case["request_id"]

    # 错票金额：2026-12-21 起登记发票时就按申请金额拦（6,000,000），
    # 原 6,200,000 的错票根本进不了库。改用 5,990,000：仍在申请金额内，
    # 但超出订单 5,800,800 的匹配容差（max(2%, 50 元) = 116,016 分）——
    # 付款时照样 MATCH_FAILED，纠错链的前提不变。
    wrong = await world.finance.post(
        f"/api/v1/requests/{request_id}/invoices",
        json={
            "supplier_id": case["supplier_id"],
            "invoice_no": _code("INV-WRONG"),
            "amount_fen": 5_990_000,
            "tax_amount_fen": 0,
            "issued_on": None,
            "attachment_id": None,
            "version": await _version(request_id),
        },
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert wrong.status_code == 201, wrong.text
    old = await _create_payment(world, request_id)
    old_id = old.json()["payment"]["id"]
    blocked = await _pay(world, old_id, await _version(request_id))
    assert blocked.status_code == 422
    assert blocked.json()["error"]["code"] == "MATCH_FAILED"

    voided = await world.finance.post(
        f"/api/v1/invoices/{wrong.json()['invoice']['id']}/void",
        json={"reason": "金额录错"},
    )
    assert voided.status_code == 200, voided.text
    replacement = await world.finance.post(
        f"/api/v1/requests/{request_id}/invoices",
        json={
            "supplier_id": case["supplier_id"],
            "invoice_no": _code("INV-RIGHT"),
            "amount_fen": 5_750_000,
            "tax_amount_fen": 0,
            "issued_on": None,
            "attachment_id": None,
            "version": await _version(request_id),
        },
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert replacement.status_code == 201, replacement.text

    stale = await _pay(world, old_id, await _version(request_id))
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "PAYMENT_AMOUNT_STALE"
    failed = await world.finance.post(
        f"/api/v1/payments/{old_id}/fail",
        json={"reason": "旧金额失效，重新建单"},
    )
    assert failed.status_code == 200, failed.text
    fresh = await _create_payment(world, request_id)
    paid = await _pay(
        world, fresh.json()["payment"]["id"], await _version(request_id)
    )
    assert paid.status_code == 200, paid.text
    assert paid.json()["amount_fen"] == 5_750_000


async def test_invoice_idempotency_payload_covers_all_fields(world: World) -> None:
    """发票幂等载荷含票面全部实质字段（2B.2 / #26，2026-12-22）。

    修复前 payload 只有 `request_id/invoice_no/amount_fen`：
    同一键换供应商、换税额、换开票日、换附件或预期版本都会被当成
    **重放**，静默拿回第一张票的响应 —— 发票记到错误供应商头上。
    修复后：同键改任一字段 → 409；同载荷重放逐字节一致。
    """
    case = await _six_computer_case_to_received(world, "发票幂等")
    request_id = case["request_id"]

    body_template: dict = {}

    async def _invoice(**overrides):
        # 请求体只建一次、之后在它上面改单字段：真实的"重试/改主意"
        # 发的是同一个请求体，不该重取 version（version 一变载荷哈希就变）。
        if not body_template:
            body_template.update(
                {
                    "supplier_id": case["supplier_id"],
                    "invoice_no": "INV-IDEM-001",
                    "amount_fen": 5_800_800,
                    "tax_amount_fen": 0,
                    "issued_on": "2026-12-20",
                    "attachment_id": None,
                    "version": await _version(request_id),
                }
            )
        return await world.finance.post(
            f"/api/v1/requests/{request_id}/invoices",
            json=body_template | overrides,
            headers={"Idempotency-Key": "idem-invoice-payload-26"},
        )

    first = await _invoice()
    assert first.status_code == 201, first.text

    # 同键同载荷 → 重放：逐字节等于第一次的响应（状态码与响应体都一致，
    # 不会真的再登记一张，也不会动 version）
    replay = await _invoice()
    assert replay.status_code == first.status_code, replay.text
    assert replay.content == first.content, "同键同载荷的重放必须返回第一次的响应"

    # 同键换供应商 → 409（修复前会被当成重放，静默成功）
    other = await world.add_supplier("发票幂等-另一家")
    switched = await _invoice(supplier_id=other["id"])
    assert switched.status_code == 409, switched.text

    # 同键换税额 → 409
    tax = await _invoice(tax_amount_fen=1)
    assert tax.status_code == 409, tax.text

    # 同键换开票日 → 409
    dated = await _invoice(issued_on="2026-12-21")
    assert dated.status_code == 409, dated.text

    # 同键换附件 → 409
    attached = await _invoice(attachment_id=str(uuid.uuid4()))
    assert attached.status_code == 409, attached.text
