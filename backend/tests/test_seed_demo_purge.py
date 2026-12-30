"""`seed_demo --purge` 的共享清理顺序（审查 1.8 / P1-8，2026-12-22）。

演示数据走**真实 HTTP 流程**，会像真实用户一样长出通知：
`event_outbox.owner_id` / `event_deliveries.recipient_id` 对 users 是 RESTRICT。
旧 purge 不删它们 → 走完审批的演示单在删账号那一步撞外键。
这条用例构造"有通知的 DEMO 数据"，断言 purge 清得干净、幂等、且不误删非 DEMO 数据。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from app.database import SessionFactory
from app.domain.budget_policy import resolve_budget_year
from app.domain.permissions import ROLE_DEPT_MANAGER, ROLE_REQUESTER
from app.infrastructure.records.approval import ApprovalFlowRecord, ApprovalTaskRecord
from app.infrastructure.records.audit import AuditLogRecord
from app.infrastructure.records.auth import UserRecord, UserRoleRecord
from app.infrastructure.records.catalog import (
    BudgetRecord,
    BudgetTransactionRecord,
    DepartmentRecord,
    PurchaseCategoryRecord,
)
from app.infrastructure.records.outbox import EventDeliveryRecord, EventOutboxRecord
from app.infrastructure.records.purchase import (
    IdempotencyRecord,
    PurchaseItemRecord,
    PurchaseRequestRecord,
    RequestEventRecord,
)
from app.main import app
from scripts.seed_demo import purge_demo
from tests.conftest import TEST_PASSWORD, Account, login_as

pytestmark = pytest.mark.integration

ONE_STEP_POLICY = {
    "steps": [
        {
            "order": 10,
            "role": "DEPT_MANAGER",
            "mode": "SINGLE",
            "when": {"gte": ["amount_fen", 0]},
        }
    ]
}


def _code(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10].upper()}"


@pytest.fixture
async def demo_world(admin_client: AsyncClient, user_factory) -> AsyncIterator[dict]:
    """一个会**长出通知**的最小演示世界：部门/品类/预算 + demo 申请人 + 经理。"""
    state: dict = {"tracked_ids": []}

    department = (
        await admin_client.post(
            "/api/v1/admin/departments",
            json={"name": "演示净测部", "code": _code("TDEP")},
        )
    ).json()
    category = (
        await admin_client.post(
            "/api/v1/admin/categories",
            json={
                "name": "演示净测品类",
                "code": _code("TCAT"),
                "approval_policy": ONE_STEP_POLICY,
            },
        )
    ).json()
    budget = (
        await admin_client.post(
            "/api/v1/admin/budgets",
            json={
                "department_id": department["id"],
                "category_id": category["id"],
                "year": resolve_budget_year(datetime.now(UTC)),
                "amount_fen": 100_000_000,
            },
        )
    ).json()
    assert budget.get("id"), budget

    demo_user = (
        await admin_client.post(
            "/api/v1/admin/users",
            json={
                "username": f"demo-purge-{uuid.uuid4().hex[:8]}",
                "password": TEST_PASSWORD,
                "full_name": "purge 净测申请人",
                "roles": [ROLE_REQUESTER],
                "department_id": department["id"],
            },
        )
    ).json()
    assert demo_user.get("id"), demo_user
    state["demo_username"] = demo_user["username"]

    manager = await user_factory(
        roles=[ROLE_DEPT_MANAGER], department_id=uuid.UUID(department["id"])
    )
    manager_client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    await login_as(manager_client, manager)

    requester = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    await login_as(
        requester,
        Account(
            id=uuid.UUID(demo_user["id"]),
            username=demo_user["username"],
            password=TEST_PASSWORD,
        ),
    )

    draft = await requester.post(
        "/api/v1/requests",
        json={"category_id": category["id"], "title": "DEMO-净测-审批完成有通知"},
    )
    assert draft.status_code == 201, draft.text
    body = draft.json()
    items = await requester.put(
        f"/api/v1/requests/{body['id']}/items",
        json={
            "version": body["version"],
            "items": [{"name": "净测物资", "quantity": 1, "unit": "件", "unit_price_fen": 5_000}],
        },
    )
    assert items.status_code == 200, items.text
    submitted = await requester.post(
        f"/api/v1/requests/{body['id']}/submit",
        json={"version": items.json()["version"]},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert submitted.status_code == 200, submitted.text

    # 经理批掉唯一一级 → 审批完成通知进 Outbox（owner/recipient 都是 demo 申请人）
    todo = (await manager_client.get("/api/v1/approvals/tasks")).json()
    mine = [item for item in todo["items"] if item["request"]["id"] == body["id"]]
    assert mine, "经理待办里要有这张单子"
    approved = await manager_client.post(
        f"/api/v1/approvals/tasks/{mine[0]['task']['id']}/approve",
        json={"version": mine[0]["task"]["version"]},
    )
    assert approved.status_code == 200, approved.text

    await requester.aclose()
    await manager_client.aclose()
    state.update(
        request_id=body["id"],
        demo_user_id=demo_user["id"],
        department_id=department["id"],
        category_id=category["id"],
        budget_id=budget.get("id"),
        manager_id=str(manager.id),
    )
    try:
        yield state
    finally:
        # purge 失败/断言失败时也要把测试主数据清掉（demo 用户与申请归 purge 管）
        async with SessionFactory() as session:
            if state.get("request_id"):
                rid = uuid.UUID(state["request_id"])
                for model in (
                    ApprovalTaskRecord,
                    ApprovalFlowRecord,
                    RequestEventRecord,
                    PurchaseItemRecord,
                ):
                    await session.execute(delete(model).where(model.request_id == rid))
                await session.execute(
                    delete(PurchaseRequestRecord).where(PurchaseRequestRecord.id == rid)
                )
            if state.get("budget_id"):
                await session.execute(
                    delete(BudgetTransactionRecord).where(
                        BudgetTransactionRecord.request_id == uuid.UUID(state["request_id"])
                    )
                )
                await session.execute(
                    delete(BudgetRecord).where(BudgetRecord.id == uuid.UUID(state["budget_id"]))
                )
            # 角色行先删（引用 user_id），账号后删
            await session.execute(
                delete(UserRoleRecord).where(
                    UserRoleRecord.user_id.in_(
                        select(UserRecord.id).where(
                            UserRecord.username.like("demo-purge-%")
                        )
                    )
                )
            )
            await session.execute(
                delete(UserRoleRecord).where(
                    UserRoleRecord.user_id == uuid.UUID(state["demo_user_id"])
                )
            )
            await session.execute(
                delete(UserRecord).where(
                    UserRecord.username.like("demo-purge-%")
                )
            )
            if state.get("category_id"):
                await session.execute(
                    delete(PurchaseCategoryRecord).where(
                        PurchaseCategoryRecord.id == uuid.UUID(state["category_id"])
                    )
                )
            if state.get("department_id"):
                # 经理（t- 账号，RESTRICT 部门）必须先于部门删除；
                # user_factory 的收尾稍后跑，删不到时这里就是兜底（幂等）。
                await session.execute(
                    delete(UserRoleRecord).where(
                        UserRoleRecord.user_id == uuid.UUID(state["manager_id"])
                    )
                )
                await session.execute(
                    delete(UserRecord).where(
                        UserRecord.id == uuid.UUID(state["manager_id"])
                    )
                )
                await session.execute(
                    delete(DepartmentRecord).where(
                        DepartmentRecord.id == uuid.UUID(state["department_id"])
                    )
                )
            target_ids = [
                str(state.get(key))
                for key in ("request_id", "demo_user_id", "department_id", "category_id", "budget_id")
                if state.get(key)
            ]
            if target_ids:
                await session.execute(
                    delete(AuditLogRecord).where(AuditLogRecord.target_id.in_(target_ids))
                )
            await session.commit()


async def test_purge_removes_http_grown_notifications_and_is_idempotent(
    demo_world: dict,
) -> None:
    request_id = uuid.UUID(demo_world["request_id"])
    demo_user_id = uuid.UUID(demo_world["demo_user_id"])

    # 前提：审批完成通知真的长出来了（这正是旧 purge 会撞的 RESTRICT 行）
    async with SessionFactory() as session:
        outbox_rows = list(
            (
                await session.scalars(
                    select(EventOutboxRecord).where(
                        EventOutboxRecord.thread_id == request_id
                    )
                )
            ).all()
        )
        assert outbox_rows, "审批完成必须有 Outbox 通知（这是本用例的前提）"
        deliveries = list(
            (
                await session.scalars(
                    select(EventDeliveryRecord).where(
                        EventDeliveryRecord.thread_id == request_id
                    )
                )
            ).all()
        )
        assert deliveries, "通知必须展开成投递行"

    await purge_demo()

    async with SessionFactory() as session:
        assert (
            await session.get(PurchaseRequestRecord, request_id)
        ) is None, "DEMO 申请要被清掉"
        assert (
            await session.get(UserRecord, demo_user_id)
        ) is None, "demo 账号要被清掉（通知已先行清掉，RESTRICT 不再挡）"
        assert (
            list(
                (
                    await session.scalars(
                        select(EventOutboxRecord.id).where(
                            EventOutboxRecord.thread_id == request_id
                        )
                    )
                ).all()
            )
            == []
        ), "thread 关联的 Outbox 要清掉"
        assert (
            list(
                (
                    await session.scalars(
                        select(EventDeliveryRecord.id).where(
                            EventDeliveryRecord.thread_id == request_id
                        )
                    )
                ).all()
            )
            == []
        ), "thread 关联的投递要清掉"
        # 不误删非 DEMO 数据：经理（t- 前缀）、部门/品类（TDEP/TCAT 前缀）都在
        assert await session.get(UserRecord, uuid.UUID(demo_world["manager_id"])) is not None
        assert (
            await session.get(DepartmentRecord, uuid.UUID(demo_world["department_id"]))
        ) is not None
        assert (
            await session.get(PurchaseCategoryRecord, uuid.UUID(demo_world["category_id"]))
        ) is not None

    # 幂等：再跑一次不报错、不删任何东西
    await purge_demo()
    async with SessionFactory() as session:
        assert (
            list(
                (
                    await session.scalars(
                        select(UserRecord.id).where(
                            UserRecord.username == demo_world["demo_username"]
                        )
                    )
                ).all()
            )
            == []
        )
        assert (
            list(
                (
                    await session.scalars(
                        select(IdempotencyRecord.id).where(
                            IdempotencyRecord.actor_id == demo_user_id
                        )
                    )
                ).all()
            )
            == []
        )
