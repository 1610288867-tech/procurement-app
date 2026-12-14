"""提交快照、会签裁剪和分页契约的集成验收。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, update

from app.database import SessionFactory
from app.domain.permissions import ROLE_PROCUREMENT, ROLE_REQUESTER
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
)
from app.infrastructure.records.decision import DecisionRecord
from app.infrastructure.records.purchase import (
    IdempotencyRecord,
    PurchaseItemRecord,
    PurchaseRequestRecord,
    RequestEventRecord,
)
from app.main import app
from tests.conftest import Account, UserFactory, create_budget, login_as

pytestmark = pytest.mark.integration


@dataclass
class World:
    admin: AsyncClient
    requester: AsyncClient
    requester_account: Account
    category_id: str
    department_id: str
    budget_id: str
    account_ids: list[uuid.UUID] = field(default_factory=list)
    requests: list[uuid.UUID] = field(default_factory=list)


@dataclass
class CatalogWorld:
    session_ids: list[uuid.UUID] = field(default_factory=list)


async def _submit(client: AsyncClient, category_id: str, title: str) -> dict:
    draft = await client.post(
        "/api/v1/requests", json={"category_id": category_id, "title": title}
    )
    assert draft.status_code == 201, draft.text
    body = draft.json()
    items = await client.put(
        f"/api/v1/requests/{body['id']}/items",
        json={
            "version": body["version"],
            "items": [{"name": "电脑", "quantity": 1, "unit": "台", "unit_price_fen": 500_000}],
        },
    )
    assert items.status_code == 200, items.text
    submitted = await client.post(
        f"/api/v1/requests/{body['id']}/submit",
        json={"version": items.json()["version"]},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert submitted.status_code == 200, submitted.text
    return submitted.json()


@pytest.fixture
async def countersign_world(
    admin_client: AsyncClient, user_factory: UserFactory
) -> AsyncIterator[World]:  # type: ignore[name-defined]
    suffix = uuid.uuid4().hex[:8]
    department = (
        await admin_client.post(
            "/api/v1/admin/departments",
            json={"name": f"t-契约部门-{suffix}", "code": f"t-DEPT-{suffix}"},
        )
    ).json()
    category = (
        await admin_client.post(
            "/api/v1/admin/categories",
            json={
                "name": f"t-契约品类-{suffix}",
                "code": f"t-CAT-{suffix}",
                "approval_policy": {
                    "steps": [
                        {
                            "order": 10,
                            "role": "DEPT_MANAGER",
                            "mode": "ALL",
                            "when": {"gte": ["amount_fen", 0]},
                        }
                    ]
                },
            },
        )
    ).json()
    budget = await create_budget(
        admin_client,
        department_id=department["id"],
        category_id=category["id"],
        amount_fen=10_000_000,
    )
    requester_account = await user_factory(
        roles=[ROLE_REQUESTER], department_id=uuid.UUID(department["id"])
    )
    managers = [
        await user_factory(
            roles=["DEPT_MANAGER"], department_id=uuid.UUID(department["id"])
        )
        for _ in range(7)
    ]
    async with SessionFactory() as session:
        for index, account in enumerate(managers):
            await session.execute(
                update(UserRecord)
                .where(UserRecord.id == account.id)
                .values(full_name=f"会签人-{index:02d}-{account.id}")
            )
        await session.commit()
    requester = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    await login_as(requester, requester_account)
    world = World(
        admin=admin_client,
        requester=requester,
        requester_account=requester_account,
        category_id=category["id"],
        department_id=department["id"],
        budget_id=budget["id"],
        account_ids=[requester_account.id, *[account.id for account in managers]],
    )
    try:
        yield world
    finally:
        request_ids = world.requests
        budget_ids = [uuid.UUID(world.budget_id)]
        category_ids = [uuid.UUID(world.category_id)]
        department_ids = [uuid.UUID(world.department_id)]
        async with SessionFactory() as session:
            if request_ids:
                await session.execute(
                    delete(ApprovalTaskRecord).where(
                        ApprovalTaskRecord.request_id.in_(request_ids)
                    )
                )
                await session.execute(
                    delete(DecisionRecord).where(
                        DecisionRecord.request_id.in_(request_ids)
                    )
                )
                await session.execute(
                    delete(ApprovalFlowRecord).where(
                        ApprovalFlowRecord.request_id.in_(request_ids)
                    )
                )
                await session.execute(
                    delete(RequestEventRecord).where(
                        RequestEventRecord.request_id.in_(request_ids)
                    )
                )
                await session.execute(
                    delete(PurchaseItemRecord).where(
                        PurchaseItemRecord.request_id.in_(request_ids)
                    )
                )
                await session.execute(
                    delete(IdempotencyRecord).where(
                        IdempotencyRecord.actor_id == world.requester_account.id
                    )
                )
                await session.execute(
                    delete(PurchaseRequestRecord).where(
                        PurchaseRequestRecord.id.in_(request_ids)
                    )
                )
            await session.execute(
                delete(BudgetTransactionRecord).where(
                    BudgetTransactionRecord.budget_id.in_(budget_ids)
                )
            )
            await session.execute(
                delete(BudgetRecord).where(BudgetRecord.id.in_(budget_ids))
            )
            await session.execute(
                delete(PurchaseCategoryRecord).where(
                    PurchaseCategoryRecord.id.in_(category_ids)
                )
            )
            await session.execute(
                update(UserRecord)
                .where(UserRecord.id.in_(world.account_ids))
                .values(department_id=None)
            )
            await session.execute(
                delete(DepartmentRecord).where(DepartmentRecord.id.in_(department_ids))
            )
            await session.commit()


async def test_snapshot_version_and_all_signer_cap_are_persisted(
    countersign_world: World,
) -> None:
    submitted = await _submit(
        countersign_world.requester, countersign_world.category_id, "契约收口"
    )
    countersign_world.requests.append(uuid.UUID(submitted["id"]))
    request_id = submitted["id"]

    flow = (
        await countersign_world.requester.get(f"/api/v1/approvals/requests/{request_id}/flow")
    ).json()
    assert flow["policy_snapshot_schema_version"] == 1
    selection = flow["approver_selection"]
    assert selection[0]["eligible_count"] == 7
    assert selection[0]["selected_count"] == 5
    assert len(selection[0]["assignee_ids"]) == 5

    decision = (
        await countersign_world.requester.get(f"/api/v1/requests/{request_id}/decision")
    ).json()
    assert decision["policy_snapshot_schema_version"] == 1

    async with SessionFactory() as session:
        rows = (
            await session.execute(
                select(ApprovalTaskRecord).where(
                    ApprovalTaskRecord.request_id == uuid.UUID(request_id)
                )
            )
        ).scalars().all()
        assert len(rows) == 5


async def test_server_pages_echo_pagination_bounds(
    admin_client: AsyncClient, user_factory: UserFactory
) -> None:
    requests = await admin_client.get("/api/v1/requests", params={"limit": 2, "offset": 3})
    assert requests.status_code == 200, requests.text
    assert requests.json()["limit"] == 2
    assert requests.json()["offset"] == 3

    procurement_account = await user_factory(roles=[ROLE_PROCUREMENT])
    procurement = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    await login_as(procurement, procurement_account)
    response = await procurement.get(
        "/api/v1/sourcing/queue", params={"limit": 2, "offset": 1}
    )
    assert response.status_code == 200, response.text
    assert response.json()["limit"] == 2
    assert response.json()["offset"] == 1
