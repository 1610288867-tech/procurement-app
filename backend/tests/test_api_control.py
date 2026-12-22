from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, update

from app.database import SessionFactory
from app.domain.permissions import (
    ROLE_DEPT_MANAGER,
    ROLE_FINANCE,
    ROLE_PROCUREMENT,
    ROLE_REQUESTER,
)
from app.infrastructure.records.approval import (
    ApprovalFlowRecord,
    ApprovalTaskRecord,
)
from app.infrastructure.records.auth import UserRecord
from app.infrastructure.records.catalog import (
    BudgetRecord,
    BudgetTransactionRecord,
    DepartmentRecord,
    PurchaseCategoryRecord,
    SupplierRecord,
)
from app.infrastructure.records.purchase import (
    PurchaseItemRecord,
    PurchaseRequestRecord,
    RequestEventRecord,
)
from app.infrastructure.records.sourcing import QuotationRecord
from app.main import app
from tests.conftest import Account, UserFactory, create_budget, login_as

pytestmark = pytest.mark.integration

VALID_POLICY = {
    "steps": [
        {"order": 10, "role": "DEPT_MANAGER", "when": {"gte": ["amount_fen", 0]}}
    ]
}
ITEM = {"name": "A4 纸", "quantity": 2, "unit": "包", "unit_price_fen": 10_000}


def _code(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10].upper()}"


class Fixture:
    def __init__(self) -> None:
        self.departments: list[uuid.UUID] = []
        self.categories: list[uuid.UUID] = []
        self.budgets: list[uuid.UUID] = []
        self.requests: list[uuid.UUID] = []
        self.actors: list[uuid.UUID] = []
        self.suppliers: list[uuid.UUID] = []

    async def purge(self) -> None:
        async with SessionFactory() as session:
            if self.requests:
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
            if self.suppliers:
                await session.execute(
                    delete(SupplierRecord).where(SupplierRecord.id.in_(self.suppliers))
                )
            if self.departments:
                await session.execute(
                    update(UserRecord)
                    .where(UserRecord.department_id.in_(self.departments))
                    .values(department_id=None)
                    .execution_options(synchronize_session=False)
                )
                await session.execute(
                    delete(DepartmentRecord).where(
                        DepartmentRecord.id.in_(self.departments)
                    )
                )
            await session.commit()


@pytest.fixture
async def fixture(user_factory: UserFactory) -> AsyncIterator[Fixture]:
    tracker = Fixture()
    try:
        yield tracker
    finally:
        await tracker.purge()


async def _actor(
    factory: UserFactory,
    fixture: Fixture,
    *,
    roles: list[str],
    department: uuid.UUID | None,
) -> tuple[AsyncClient, Account]:
    account = await factory(roles=roles, department_id=department)
    fixture.actors.append(account.id)
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    await login_as(client, account)
    return client, account


@pytest.fixture
async def world(admin_client: AsyncClient, user_factory: UserFactory, fixture: Fixture):
    department = (
        await admin_client.post(
            "/api/v1/admin/departments", json={"name": "行政部", "code": _code("TDEP")}
        )
    ).json()
    fixture.departments.append(uuid.UUID(department["id"]))
    category = (
        await admin_client.post(
            "/api/v1/admin/categories",
            json={
                "name": "办公用品",
                "code": _code("TCAT"),
                "approval_policy": VALID_POLICY,
            },
        )
    ).json()
    fixture.categories.append(uuid.UUID(category["id"]))
    dept_id = uuid.UUID(department["id"])
    client, account = await _actor(
        user_factory, fixture, roles=[ROLE_REQUESTER], department=dept_id
    )
    manager_client, _ = await _actor(
        user_factory, fixture, roles=[ROLE_DEPT_MANAGER], department=dept_id
    )
    budget = await create_budget(
        admin_client, department_id=department["id"], category_id=category["id"]
    )
    fixture.budgets.append(uuid.UUID(budget["id"]))
    return {
        "department": department,
        "category": category,
        "budget": budget,
        "client": client,
        "manager_client": manager_client,
    }


async def _ready_draft(world: dict, fixture: Fixture) -> dict:
    client = world["client"]
    response = await client.post(
        "/api/v1/requests",
        json={
            "category_id": world["category"]["id"],
            "title": "预演检查",
            "urgency": "NORMAL",
            "needed_on": "2026-12-20",
        },
    )
    assert response.status_code == 201, response.text
    draft = response.json()
    fixture.requests.append(uuid.UUID(draft["id"]))
    response = await client.put(
        f"/api/v1/requests/{draft['id']}/items",
        json={"version": draft["version"], "items": [ITEM]},
    )
    assert response.status_code == 200, response.text
    return response.json()


async def test_preview_is_read_only_and_matches_formal_submission(
    world: dict, fixture: Fixture
) -> None:
    client = world["client"]
    draft = await _ready_draft(world, fixture)

    async def counts() -> tuple[int, int, int, int]:
        async with SessionFactory() as session:
            flows = len(
                (
                    await session.scalars(
                        select(ApprovalFlowRecord).where(
                            ApprovalFlowRecord.request_id == uuid.UUID(draft["id"])
                        )
                    )
                ).all()
            )
            tasks = len(
                (
                    await session.scalars(
                        select(ApprovalTaskRecord).where(
                            ApprovalTaskRecord.request_id == uuid.UUID(draft["id"])
                        )
                    )
                ).all()
            )
            transactions = len(
                (
                    await session.scalars(
                        select(BudgetTransactionRecord).where(
                            BudgetTransactionRecord.request_id == uuid.UUID(draft["id"])
                        )
                    )
                ).all()
            )
            request = await session.get(
                PurchaseRequestRecord, uuid.UUID(draft["id"])
            )
            return flows, tasks, transactions, request.version

    before = await counts()
    preview = await client.get(f"/api/v1/requests/{draft['id']}/submission-preview")
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["can_submit"] is True
    assert body["request_version"] == draft["version"]
    assert body["policy_version"] == world["category"]["version"]
    assert body["approval_steps"] == [
        {
            "order": 10,
            "role": "DEPT_MANAGER",
            "mode": "SINGLE",
            "source": "POLICY",
            "clause_key": None,
            "clause_version": None,
            "candidate_count": 1,
            "eligible_count": 1,
            "selected_count": 1,
            "planned_task_count": 1,
            "reason": "品类审批策略命中",
        }
    ]
    assert body["budget"]["projected_available_fen"] >= 0
    assert body["issues"] == []
    assert await counts() == before

    submitted = await client.post(
        f"/api/v1/requests/{draft['id']}/submit",
        json={"version": draft["version"]},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert submitted.status_code == 200, submitted.text
    async with SessionFactory() as session:
        tasks = (
            await session.scalars(
                select(ApprovalTaskRecord).where(
                    ApprovalTaskRecord.request_id == uuid.UUID(draft["id"])
                )
            )
        ).all()
    assert len(tasks) == body["approval_steps"][0]["planned_task_count"]
    assert tasks[0].role == body["approval_steps"][0]["role"]
    assert tasks[0].mode == body["approval_steps"][0]["mode"]


async def test_preview_reports_empty_items_without_writes(
    world: dict, fixture: Fixture
) -> None:
    client = world["client"]
    response = await client.post(
        "/api/v1/requests",
        json={
            "category_id": world["category"]["id"],
            "title": "空明细",
        },
    )
    draft = response.json()
    fixture.requests.append(uuid.UUID(draft["id"]))
    preview = await client.get(f"/api/v1/requests/{draft['id']}/submission-preview")
    assert preview.status_code == 200
    body = preview.json()
    assert body["can_submit"] is False
    assert body["issues"][0]["area"] == "REQUEST"
    assert body["issues"][0]["code"] == "NOT_SUBMITTABLE"


async def test_preview_permissions_and_in_approval_readback(
    world: dict, fixture: Fixture, user_factory: UserFactory
) -> None:
    client = world["client"]
    outside, _ = await _actor(
        user_factory,
        fixture,
        roles=[ROLE_REQUESTER],
        department=None,
    )
    draft = await _ready_draft(world, fixture)
    assert (
        await world["manager_client"].get(
            f"/api/v1/requests/{draft['id']}/submission-preview"
        )
    ).status_code == 403
    assert (
        await outside.get(f"/api/v1/requests/{draft['id']}/submission-preview")
    ).status_code == 404
    submitted = await client.post(
        f"/api/v1/requests/{draft['id']}/submit",
        json={"version": draft["version"]},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert submitted.status_code == 200
    readback = await client.get(f"/api/v1/requests/{draft['id']}/submission-preview")
    assert readback.status_code == 200, readback.text
    body = readback.json()
    assert body["can_submit"] is False
    assert body["approval_steps"][0]["role"] == "DEPT_MANAGER"
    assert body["issues"] == [
        {
            "area": "REQUEST",
            "code": "ALREADY_IN_APPROVAL",
            "message": "申请已提交，当前仅只读回看审批计划，不能再次提交。",
        }
    ]
    fixture.requests.append(uuid.UUID(draft["id"]))


async def test_control_evidence_permissions_and_snapshot(
    world: dict, fixture: Fixture, admin_client: AsyncClient, user_factory: UserFactory
) -> None:
    client = world["client"]
    finance, _ = await _actor(
        user_factory, fixture, roles=[ROLE_FINANCE], department=None
    )
    procurement, _ = await _actor(
        user_factory, fixture, roles=[ROLE_PROCUREMENT], department=None
    )
    draft = await _ready_draft(world, fixture)
    submitted = await client.post(
        f"/api/v1/requests/{draft['id']}/submit",
        json={"version": draft["version"]},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert submitted.status_code == 200, submitted.text

    requester = (
        await client.get(f"/api/v1/requests/{draft['id']}/control-evidence")
    ).json()
    assert requester["schema_version"] == "1.1"
    assert requester["record"]["request"]["data"]["needed_on"] == "2026-12-20"
    assert requester["record"]["sourcing"]["status"] == "NOT_PERMITTED"
    assert requester["record"]["fulfillment"]["status"] == "NOT_PERMITTED"
    assert requester["record"]["approval"]["status"] == "OK"
    assert requester["record"]["match"]["status"] == "NOT_PERMITTED"
    assert requester["record"]["budget"]["status"] == "NOT_PERMITTED"
    assert "storage_key" not in str(requester["record"]["attachments"])

    finance_body = (
        await finance.get(f"/api/v1/requests/{draft['id']}/control-evidence")
    ).json()
    assert finance_body["record"]["match"]["status"] == "OK"
    assert finance_body["record"]["sourcing"]["status"] == "NOT_PRESENT"
    assert finance_body["record"]["fulfillment"]["status"] == "NOT_PRESENT"
    assert finance_body["record"]["budget"]["status"] == "OK"
    assert finance_body["record"]["budget"]["data"]["snapshot"]["reserved_fen"] == 20_000

    procurement_body = (
        await procurement.get(f"/api/v1/requests/{draft['id']}/control-evidence")
    ).json()
    assert procurement_body["record"]["match"]["status"] == "OK"
    assert procurement_body["record"]["sourcing"]["status"] == "NOT_PRESENT"
    assert procurement_body["record"]["fulfillment"]["status"] == "NOT_PRESENT"
    assert procurement_body["record"]["budget"]["status"] == "NOT_PERMITTED"

    admin_body = (
        await admin_client.get(f"/api/v1/requests/{draft['id']}/control-evidence")
    ).json()
    assert admin_body["record"]["budget"]["status"] == "OK"
    assert admin_body["record"]["match"]["status"] == "NOT_PERMITTED"
    assert admin_body["record"]["sourcing"]["status"] == "NOT_PERMITTED"
    assert admin_body["record"]["fulfillment"]["status"] == "NOT_PERMITTED"

    async with SessionFactory() as session:
        assert (
            len(
                (
                    await session.scalars(
                        select(ApprovalTaskRecord).where(
                            ApprovalTaskRecord.request_id == uuid.UUID(draft["id"])
                        )
                    )
                ).all()
            )
            == 1
        )


async def test_control_evidence_sourcing_uses_effective_quote_snapshot(
    world: dict,
    fixture: Fixture,
    admin_client: AsyncClient,
    user_factory: UserFactory,
) -> None:
    draft = await _ready_draft(world, fixture)
    submitted = await world["client"].post(
        f"/api/v1/requests/{draft['id']}/submit",
        json={"version": draft["version"]},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert submitted.status_code == 200, submitted.text

    supplier = await admin_client.post(
        "/api/v1/admin/suppliers",
        json={"name": "证据报价供应商", "code": _code("TSUP")},
    )
    supplier_body = supplier.json()
    fixture.suppliers.append(uuid.UUID(supplier_body["id"]))
    me = (await admin_client.get("/api/v1/auth/me")).json()
    actor_id = uuid.UUID(me["id"])

    async with SessionFactory() as session:
        request_id = uuid.UUID(draft["id"])
        session.add(
            QuotationRecord(
                request_id=request_id,
                supplier_id=uuid.UUID(supplier_body["id"]),
                amount=9_000,
                currency="CNY",
                status="SELECTED",
                selection_reason="交付更稳",
                created_by=actor_id,
                valid_until=None,
            )
        )
        session.add(
            RequestEventRecord(
                request_id=request_id,
                event_type="QUOTATION_AWARDED",
                from_status="SOURCING",
                to_status="AWARDED",
                actor_id=actor_id,
                payload={
                    "supplier_id": supplier_body["id"],
                    "effective_quotes": [
                        {
                            "supplier_id": supplier_body["id"],
                            "amount_fen": 9_000,
                            "valid_until": None,
                        },
                        {
                            "supplier_id": str(uuid.uuid4()),
                            "amount_fen": 10_000,
                            "valid_until": None,
                        },
                    ],
                },
            )
        )
        await session.commit()

    procurement, _ = await _actor(
        user_factory,
        fixture,
        roles=[ROLE_PROCUREMENT],
        department=None,
    )
    body = (
        await procurement.get(f"/api/v1/requests/{draft['id']}/control-evidence")
    ).json()
    sourcing = body["record"]["sourcing"]
    assert sourcing["status"] == "OK"
    assert sourcing["data"]["quotation_count"] == 1
    assert sourcing["data"]["effective_quote_count"] == 2
    assert sourcing["data"]["lowest_effective_unit_price_fen"] == 9_000


async def test_draft_control_evidence_has_no_approval(
    world: dict,
    fixture: Fixture,
    admin_client: AsyncClient,
) -> None:
    draft = await _ready_draft(world, fixture)
    body = (
        await world["client"].get(
            f"/api/v1/requests/{draft['id']}/control-evidence"
        )
    ).json()
    assert body["record"]["approval"]["status"] == "NOT_PRESENT"
    assert body["record"]["sourcing"]["status"] == "NOT_PERMITTED"
    assert body["record"]["fulfillment"]["status"] == "NOT_PERMITTED"
    # 预算分区只给财务/管理员；申请人即使看得到申请，也不因此获得预算流水。
    assert body["record"]["budget"]["status"] == "NOT_PERMITTED"
    admin_draft = (
        await admin_client.get(f"/api/v1/requests/{draft['id']}/control-evidence")
    ).json()
    # 草稿尚未认领预算且没有流水，所以分区语义是“当前阶段尚未产生”。
    assert admin_draft["record"]["budget"]["status"] == "NOT_PRESENT"
    assert body["record"]["budget"]["data"] is None


async def test_control_evidence_releases_hide_quote_details_from_requester(
    world: dict, fixture: Fixture, user_factory: UserFactory
) -> None:
    """口径①：证据包 `releases` 对申请人走与时间线**同一个**收口函数。

    各家报价登记事件整条剔除；定标事件保留成交供应商与成交价、
    裁掉定标理由与各家有效报价；财务原样可见。
    """
    client = world["client"]
    finance, _ = await _actor(user_factory, fixture, roles=[ROLE_FINANCE], department=None)
    draft = await _ready_draft(world, fixture)
    submitted = await client.post(
        f"/api/v1/requests/{draft['id']}/submit",
        json={"version": draft["version"]},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert submitted.status_code == 200, submitted.text

    async with SessionFactory() as session:
        requester_id = await session.scalar(
            select(PurchaseRequestRecord.requester_id).where(
                PurchaseRequestRecord.id == uuid.UUID(draft["id"])
            )
        )
        session.add_all(
            [
                RequestEventRecord(
                    id=uuid.uuid4(),
                    request_id=uuid.UUID(draft["id"]),
                    event_type="QUOTATION_ADDED",
                    from_status="SOURCING",
                    to_status="SOURCING",
                    actor_id=requester_id,
                    payload={"supplier_name": "同行甲", "amount_fen": 230_000},
                ),
                RequestEventRecord(
                    id=uuid.uuid4(),
                    request_id=uuid.UUID(draft["id"]),
                    event_type="QUOTATION_AWARDED",
                    from_status="SOURCING",
                    to_status="AWARDED",
                    actor_id=requester_id,
                    payload={
                        "supplier_name": "中标乙",
                        "deal_unit_price_fen": 120_000,
                        "selection_reason": "价格最低",
                        "effective_quotes": [
                            {"supplier_name": "同行甲", "amount_fen": 230_000}
                        ],
                    },
                ),
            ]
        )
        await session.commit()

    requester_body = (
        await client.get(f"/api/v1/requests/{draft['id']}/control-evidence")
    ).json()
    requester_releases = {
        row["event_type"]: row["payload"] for row in requester_body["releases"]
    }
    assert "QUOTATION_ADDED" not in requester_releases, "各家报价登记事件整条剔除"
    award = requester_releases["QUOTATION_AWARDED"]
    assert award["supplier_name"] == "中标乙"
    assert award["deal_unit_price_fen"] == 120_000
    assert "selection_reason" not in award
    assert "effective_quotes" not in award

    finance_body = (
        await finance.get(f"/api/v1/requests/{draft['id']}/control-evidence")
    ).json()
    finance_award = next(
        row["payload"]
        for row in finance_body["releases"]
        if row["event_type"] == "QUOTATION_AWARDED"
    )
    assert finance_award["selection_reason"] == "价格最低"
    assert finance_award["effective_quotes"]
