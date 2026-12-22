"""供应商绩效接口（M19 / 阶段 6.1）。

只测"接线对不对"：口径本身在 `tests/test_supplier_performance.py` 里用纯函数测，
这里造一组真实的行（订单 5 天前下、3 天前收、验收 9/10、同行报价 12 万 vs 中标 10 万），
确认接口把它们拼成看板要的那几个数。

为什么直接写库而不是走全流程：走到"已收货"要先审批 + 定标 + 下单 + 收货四步，
那四步的回归在 `test_api_fulfillment.py` 里已经有了；这里再造一遍只会让本用例
慢 3 倍，却在别人改审批链时替别人红。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select

from app.database import SessionFactory
from app.infrastructure.records.catalog import (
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
from app.infrastructure.records.purchase import PurchaseRequestRecord, RequestEventRecord
from app.infrastructure.records.sourcing import QuotationRecord
from tests.conftest import login_as

pytestmark = pytest.mark.integration


@pytest.fixture
async def performance_world(
    admin_client: AsyncClient, user_factory
) -> AsyncIterator[dict[str, object]]:
    """建一家供应商 + 一个部门/品类 + 一张申请/订单/收货单/两条报价。"""
    stamp = uuid.uuid4().hex[:8].upper()

    department = await admin_client.post(
        "/api/v1/admin/departments",
        json={"code": f"PERF-{stamp}", "name": f"绩效部 {stamp}"},
    )
    assert department.status_code == 201, department.text
    category = await admin_client.post(
        "/api/v1/admin/categories",
        json={
            "name": f"绩效品类 {stamp}",
            "code": f"PERFCAT-{stamp}",
            "form_schema": {},
            "approval_policy": {
                "steps": [
                    {
                        "order": 1,
                        "role": "DEPT_MANAGER",
                        "mode": "SINGLE",
                        "when": {"gte": ["amount_fen", 0]},
                    }
                ]
            },
        },
    )
    assert category.status_code == 201, category.text

    supplier = await admin_client.post(
        "/api/v1/admin/suppliers",
        json={
            "name": f"绩效供应商 {stamp}",
            "code": f"SP-{stamp}",
            # 10 天后到期 → EXPIRING（提醒窗口是 30 天）
            "qualification_expires_at": (
                datetime.now(UTC) + timedelta(days=10)
            ).isoformat(),
        },
    )
    assert supplier.status_code == 201, supplier.text
    supplier_row = supplier.json()

    peer = await admin_client.post(
        "/api/v1/admin/suppliers",
        json={"name": f"同行 {stamp}", "code": f"PEER-{stamp}"},
    )
    assert peer.status_code == 201, peer.text
    peer_row = peer.json()

    expired_peer = await admin_client.post(
        "/api/v1/admin/suppliers",
        json={"name": f"过期同行 {stamp}", "code": f"EXPIREDPEER-{stamp}"},
    )
    assert expired_peer.status_code == 201, expired_peer.text
    expired_peer_row = expired_peer.json()

    requester = await user_factory(roles=["REQUESTER"])
    me = await admin_client.get("/api/v1/auth/me")
    assert me.status_code == 200, me.text
    admin_id = uuid.UUID(me.json()["id"])

    async with SessionFactory() as session:
        department_row = (
            await session.execute(
                select(DepartmentRecord).where(DepartmentRecord.code == f"PERF-{stamp}")
            )
        ).scalar_one()
        category_row = (
            await session.execute(
                select(PurchaseCategoryRecord).where(
                    PurchaseCategoryRecord.code == f"PERFCAT-{stamp}"
                )
            )
        ).scalar_one()

        now = datetime.now(UTC)
        request = PurchaseRequestRecord(
            code=f"PR-PERF-{stamp}",
            requester_id=requester.id,
            department_id=department_row.id,
            category_id=category_row.id,
            title=f"绩效抽样单 {stamp}",
            amount_total=100_000,
            status="PAID",
            version=1,
            form_data={},
        )
        session.add(request)
        await session.flush()

        order = PurchaseOrderRecord(
            request_id=request.id,
            supplier_id=uuid.UUID(supplier_row["id"]),
            order_no=f"PO-{stamp}",
            amount=100_000,
            status="RECEIVED",
            created_by=admin_id,
            ordered_at=now - timedelta(days=5),
            promised_on=(now - timedelta(days=3)).date(),
        )
        session.add(order)
        await session.flush()
        order_line = PurchaseOrderLineRecord(
            order_id=order.id,
            item_id=uuid.uuid4(),
            line_no=1,
            name="绩效物料",
            spec=None,
            quantity=10,
            unit="件",
            unit_price=10_000,
            amount=100_000,
        )
        session.add(order_line)
        receipt = GoodsReceiptRecord(
            request_id=request.id,
            order_id=order.id,
            receiver_id=requester.id,
            status="RECEIVED",
            note=None,
            received_at=now - timedelta(days=3),
        )
        session.add(receipt)
        await session.flush()
        session.add(
            GoodsReceiptLineRecord(
                receipt_id=receipt.id,
                order_line_id=order_line.id,
                accepted_quantity=9,
            )
        )
        # 同行报价单价 120 元，这家中标单价 100 元 → (100-120)/120 = -0.1667
        session.add(
            QuotationRecord(
                request_id=request.id,
                supplier_id=uuid.UUID(supplier_row["id"]),
                amount=10_000,
                currency="CNY",
                status="SELECTED",
                created_by=admin_id,
                valid_until=None,
            )
        )
        session.add(
            QuotationRecord(
                request_id=request.id,
                supplier_id=uuid.UUID(peer_row["id"]),
                amount=12_000,
                currency="CNY",
                status="SUBMITTED",
                created_by=admin_id,
                valid_until=None,
            )
        )
        # 这条报价在定标时已经失效；当前仍存在只是历史记录。
        session.add(
            QuotationRecord(
                request_id=request.id,
                supplier_id=uuid.UUID(expired_peer_row["id"]),
                amount=30_000,
                currency="CNY",
                status="NOT_SELECTED",
                created_by=admin_id,
                valid_until=now - timedelta(days=2),
            )
        )
        session.add(
            RequestEventRecord(
                request_id=request.id,
                event_type="QUOTATION_AWARDED",
                from_status="SOURCING",
                to_status="AWARDED",
                actor_id=admin_id,
                payload={
                    "supplier_id": supplier_row["id"],
                    "effective_quotes": [
                        {
                            "supplier_id": peer_row["id"],
                            "amount_fen": 12_000,
                            "valid_until": None,
                        }
                    ],
                },
            )
        )
        await session.commit()
        request_id = request.id
        order_id = order.id

    try:
        yield {"stamp": stamp, "supplier": supplier_row, "requester": requester}
    finally:
        async with SessionFactory() as session:
            await session.execute(
                delete(GoodsReceiptRecord).where(GoodsReceiptRecord.order_id == order_id)
            )
            await session.execute(
                delete(PurchaseOrderRecord).where(PurchaseOrderRecord.id == order_id)
            )
            await session.execute(
                delete(PurchaseRequestRecord).where(PurchaseRequestRecord.id == request_id)
            )
            await session.execute(
                delete(SupplierRecord).where(
                    SupplierRecord.id.in_(
                        [
                            uuid.UUID(supplier_row["id"]),
                            uuid.UUID(peer_row["id"]),
                            uuid.UUID(expired_peer_row["id"]),
                        ]
                    )
                )
            )
            await session.execute(
                delete(DepartmentRecord).where(DepartmentRecord.id == department_row.id)
            )
            await session.execute(
                delete(PurchaseCategoryRecord).where(
                    PurchaseCategoryRecord.id == category_row.id
                )
            )
            await session.commit()


async def test_performance_aggregates_delivery_acceptance_and_price(
    performance_world: dict[str, object], admin_client: AsyncClient
) -> None:
    supplier = performance_world["supplier"]
    stamp = performance_world["stamp"]
    assert isinstance(supplier, dict)

    response = await admin_client.get(f"/api/v1/suppliers/{supplier['id']}/performance")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["supplier_code"] == f"SP-{stamp}"
    assert body["delivery"]["order_count"] == 1
    assert body["delivery"]["delivered_count"] == 1
    assert body["delivery"]["avg_days"] == 2.0
    assert body["delivery"]["undelivered_alert_count"] == 0
    assert body["on_time_delivery_rate"] == 1.0
    assert body["promised_delivered_count"] == 1
    assert body["promised_overdue_open_count"] == 0
    assert body["accepted_quantity"] == 9
    assert body["ordered_quantity"] == 10
    assert body["acceptance_rate"] == 0.9
    # 中标单价 100 元 vs 同行单价 120 元
    assert body["price_deviation"] == -0.1667
    assert body["peer_quote_count"] == 1
    assert body["qualification_state"] == "EXPIRING"
    assert body["days_until_expiry"] in (9, 10)
    assert len(body["orders"]) == 1
    assert body["orders"][0]["delivery_days"] == 2.0
    assert body["orders"][0]["promised_on"] == (datetime.now(UTC) - timedelta(days=3)).date().isoformat()


async def test_undelivered_order_does_not_drag_down_acceptance_rate(
    performance_world: dict[str, object], admin_client: AsyncClient
) -> None:
    """**未收货的订单不进合格率分母**：它反映"还没到货"，不是"货不合格"。

    旧实现分母按全部订单取（含未收货），与注释承诺的"分母相同"正好相反 ——
    一张 100 件的未收货订单会把 9/10 拉成 9/110。分母改为与分子同一集合
    （已收货订单）后，合格率保持 0.9；未收货订单改由超期未收货计数呈现。
    """
    supplier = performance_world["supplier"]
    stamp = performance_world["stamp"]
    assert isinstance(supplier, dict)

    # 给这家供应商再插一张**未收货**的大订单（100 件）。
    # 一张申请只能有一张订单（uq_order_request），所以新订单挂在新申请上。
    me = await admin_client.get("/api/v1/auth/me")
    admin_id = uuid.UUID(me.json()["id"])
    async with SessionFactory() as session:
        first_request = (
            await session.execute(
                select(PurchaseRequestRecord).where(
                    PurchaseRequestRecord.code == f"PR-PERF-{stamp}"
                )
            )
        ).scalar_one()
        open_request = PurchaseRequestRecord(
            code=f"PR-PERF-OPEN-{stamp}",
            requester_id=first_request.requester_id,
            department_id=first_request.department_id,
            category_id=first_request.category_id,
            title=f"绩效未收货单 {stamp}",
            amount_total=1_000_000,
            status="ORDERED",
            version=1,
            form_data={},
        )
        session.add(open_request)
        await session.flush()
        open_order = PurchaseOrderRecord(
            request_id=open_request.id,
            supplier_id=uuid.UUID(supplier["id"]),
            order_no=f"PO-OPEN-{stamp}",
            amount=1_000_000,
            status="ORDERED",
            created_by=admin_id,
            ordered_at=datetime.now(UTC) - timedelta(days=1),
        )
        session.add(open_order)
        await session.flush()
        session.add(
            PurchaseOrderLineRecord(
                order_id=open_order.id,
                item_id=uuid.uuid4(),
                line_no=1,
                name="未到货物料",
                spec=None,
                quantity=100,
                unit="件",
                unit_price=10_000,
                amount=1_000_000,
            )
        )
        await session.commit()
        open_request_id = open_request.id
        open_order_id = open_order.id

    try:
        response = await admin_client.get(
            f"/api/v1/suppliers/{supplier['id']}/performance"
        )
        assert response.status_code == 200, response.text
        body = response.json()

        assert body["accepted_quantity"] == 9
        assert body["ordered_quantity"] == 10, "分母只含已收货订单"
        assert body["acceptance_rate"] == 0.9
        # 未收货订单仍在交付侧可见（超期未收货计数）
        assert body["delivery"]["order_count"] == 2
        assert body["delivery"]["delivered_count"] == 1
    finally:
        async with SessionFactory() as session:
            await session.execute(
                delete(PurchaseOrderLineRecord).where(
                    PurchaseOrderLineRecord.order_id == open_order_id
                )
            )
            await session.execute(
                delete(PurchaseOrderRecord).where(PurchaseOrderRecord.id == open_order_id)
            )
            await session.execute(
                delete(PurchaseRequestRecord).where(
                    PurchaseRequestRecord.id == open_request_id
                )
            )
            await session.commit()


async def test_performance_is_not_visible_to_requesters(
    performance_world: dict[str, object], admin_client: AsyncClient
) -> None:
    supplier = performance_world["supplier"]
    requester = performance_world["requester"]
    assert isinstance(supplier, dict)

    await login_as(admin_client, requester)
    response = await admin_client.get(f"/api/v1/suppliers/{supplier['id']}/performance")
    # 里面有同行报价与中标价的差额，申请人看到等于把比价底牌摊开
    assert response.status_code == 403, response.text


async def test_unknown_supplier_is_404(admin_client: AsyncClient) -> None:
    response = await admin_client.get(f"/api/v1/suppliers/{uuid.uuid4()}/performance")
    assert response.status_code == 404, response.text
