"""终止终态的集成测试（口径⑤，2026-12-21）：真数据库 + 真 HTTP。

口径⑤拍板的验收项：

    采购在 SOURCING / AWARDED 发起终止（只写事件，不改状态）
    财务确认后 `TERMINATED`（终态）+ 同一事务释放预算预留
    ORDERED 不可终止（已给供应商发单，不在首批范围）
    发起只留给采购（403）；确认必须先有发起事件（409）

============================ 为什么跑真实链路 ============================
终止的前置是 SOURCING / AWARDED，所以每个用例都要跑一段真实链路：
建草稿 → 提交 → 审批通过（→ 报价 → 定标）。
直接 UPDATE 状态列会绕过"预算预留真的发生过"—— 而终止要验的核心
恰恰是"释放的金额与预留对得上"。

预留金额 = 提交时的申请总额（10×2500 + 2×4000 = **33000 分**），
与定标无关：预留认领发生在提交，释放按流水算还占着多少。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from app.database import SessionFactory
from app.domain.enums import TX_RELEASE, RequestStatus
from app.domain.permissions import (
    ROLE_DEPT_MANAGER,
    ROLE_FINANCE,
    ROLE_PROCUREMENT,
    ROLE_REQUESTER,
)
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
    PurchaseOrderLineRecord,
    PurchaseOrderRecord,
)
from app.infrastructure.records.purchase import (
    IdempotencyRecord,
    PurchaseItemRecord,
    PurchaseRequestRecord,
    RequestEventRecord,
)
from app.infrastructure.records.sourcing import QuotationRecord
from app.main import app
from tests.conftest import Account, UserFactory, create_budget, login_as
from tests.outbox_cleanup import purge_event_outbox

pytestmark = pytest.mark.integration

#: 比价线调高：终止用例不关心"要不要三家"，只关心发起与确认。
HIGH_THRESHOLD = 100_000_000

FULL_POLICY = {
    "steps": [
        {"order": 10, "role": "DEPT_MANAGER", "mode": "SINGLE", "when": {"gte": ["amount_fen", 0]}},
        {"order": 20, "role": "DEPT_HEAD", "mode": "SINGLE", "when": {"gte": ["amount_fen", 100_000]}},
    ],
}

#: 明细合计：10×2500 + 2×4000 —— 提交时的预留就是它，终止释放的也必须是它。
SUBMITTED_AMOUNT_FEN = 33_000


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
        self.admin_client: AsyncClient
        self.requester: AsyncClient
        self.manager: AsyncClient
        self.procurement: AsyncClient
        self.finance: AsyncClient
        self._factory: UserFactory

    async def make(
        self, roles: list[str], department_id: uuid.UUID | None
    ) -> tuple[AsyncClient, Account]:
        account = await self._factory(roles=roles, department_id=department_id)
        self.actors.append(account.id)
        client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        await login_as(client, account)
        return client, account

    async def add_supplier(self, name: str = "终止测试供应商") -> dict:
        response = await self.admin_client.post(
            "/api/v1/admin/suppliers",
            json={"name": f"{name}-{uuid.uuid4().hex[:6]}", "code": _code("SUP")},
        )
        assert response.status_code == 201, response.text
        body = response.json()
        self.suppliers.append(uuid.UUID(body["id"]))
        return body

    async def purge(self) -> None:
        """按外键顺序清理（与履约测试同一套顺序）。"""
        async with SessionFactory() as session:
            await purge_event_outbox(
                session,
                request_ids=self.requests,
                actor_ids=self.actors,
            )
            if self.requests:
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
            "/api/v1/admin/departments", json={"name": "终止测试部", "code": _code("TDEP")}
        )
    ).json()
    state.departments.append(uuid.UUID(department["id"]))
    dept_id = uuid.UUID(department["id"])

    category = (
        await admin_client.post(
            "/api/v1/admin/categories",
            json={
                "name": "终止测试品类",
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
        amount_fen=100_000_000,
    )
    state.budgets.append(uuid.UUID(budget["id"]))

    state.requester, _ = await state.make([ROLE_REQUESTER], dept_id)
    state.manager, _ = await state.make([ROLE_DEPT_MANAGER], dept_id)
    state.procurement, _ = await state.make([ROLE_PROCUREMENT], dept_id)
    state.finance, _ = await state.make([ROLE_FINANCE], dept_id)

    try:
        yield state
    finally:
        for client in (state.requester, state.manager, state.procurement, state.finance):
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


async def _drive_to_sourcing(world: World) -> dict:
    """真实链路推到 SOURCING：建草稿 → 明细 → 提交 → 审批通过（预算同事务预留）。"""
    draft = await world.requester.post(
        "/api/v1/requests", json={"category_id": world.category["id"], "title": "终止测试单"}
    )
    body = draft.json()
    world.requests.append(uuid.UUID(body["id"]))

    items = await world.requester.put(
        f"/api/v1/requests/{body['id']}/items",
        json={
            "version": body["version"],
            "items": [
                {"name": "A4 复印纸", "quantity": 10, "unit": "包", "unit_price_fen": 2_500},
                {"name": "订书机", "quantity": 2, "unit": "台", "unit_price_fen": 4_000},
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

    detail = (await world.requester.get(f"/api/v1/requests/{body['id']}")).json()
    assert detail["request"]["status"] == RequestStatus.SOURCING.value
    return detail["request"]


async def _drive_to_awarded(world: World) -> dict:
    """SOURCING 之后再走报价 + 定标（只挂一家，比价线已调高不拦）。"""
    request = await _drive_to_sourcing(world)
    request_id = request["id"]

    supplier = await world.add_supplier("中标供应商")
    quoted = await world.procurement.post(
        f"/api/v1/requests/{request_id}/quotations",
        json={"supplier_id": supplier["id"], "amount_fen": 2_000},
    )
    assert quoted.status_code == 201, quoted.text

    version = (await world.requester.get(f"/api/v1/requests/{request_id}")).json()["request"][
        "version"
    ]
    awarded = await world.procurement.post(
        f"/api/v1/requests/{request_id}/award",
        json={"supplier_id": supplier["id"], "version": version},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert awarded.status_code == 200, awarded.text
    return awarded.json()["request"]


async def _initiate(client: AsyncClient, request_id: str, reason: str = "需求取消"):
    return await client.post(
        f"/api/v1/requests/{request_id}/termination",
        json={"reason": reason},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )


async def _confirm(client: AsyncClient, request_id: str, version: int):
    return await client.post(
        f"/api/v1/requests/{request_id}/termination/confirm",
        json={"version": version},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )


async def _event_types(request_id: str) -> list[str]:
    async with SessionFactory() as session:
        rows = await session.scalars(
            select(RequestEventRecord.event_type).where(
                RequestEventRecord.request_id == uuid.UUID(request_id)
            )
        )
        return list(rows)


async def _budget_state(budget_id: str) -> tuple[int, int]:
    async with SessionFactory() as session:
        row = await session.get(BudgetRecord, uuid.UUID(budget_id))
        assert row is not None
        return int(row.amount_reserved), int(row.amount_spent)


async def _release_row(request_id: str) -> BudgetTransactionRecord | None:
    async with SessionFactory() as session:
        row = await session.scalar(
            select(BudgetTransactionRecord).where(
                BudgetTransactionRecord.request_id == uuid.UUID(request_id),
                BudgetTransactionRecord.kind == TX_RELEASE,
            )
        )
        if row is not None:
            session.expunge(row)
        return row


# ================================================================ 1. 主线


async def test_sourcing_termination_releases_reservation(world: World) -> None:
    """**主线：SOURCING 发起 → 财务确认 → TERMINATED + 预算 RELEASE 33000。**

    发起**不改状态**（还是 SOURCING）；确认那一步状态、closed_at、
    预算释放流水在**同一个事务**里落库 —— 少任何一样都是坏账。
    """
    request = await _drive_to_sourcing(world)
    request_id = request["id"]

    reserved_before, _ = await _budget_state(world.budgets[0].hex)
    assert reserved_before == SUBMITTED_AMOUNT_FEN, "提交时同事务预留了 33000 分"

    initiated = await _initiate(world.procurement, request_id)
    assert initiated.status_code == 200, initiated.text
    assert initiated.json()["status"] == RequestStatus.SOURCING.value, (
        "发起只挂终止意愿，主单状态不动"
    )
    assert "REQUEST_TERMINATION_REQUESTED" in await _event_types(request_id)

    # 非财务确认 403（发起与确认的角色分开 —— 这对闸的本意）
    forbidden = await _confirm(world.procurement, request_id, initiated.json()["version"])
    assert forbidden.status_code == 403, forbidden.text

    confirmed = await _confirm(world.finance, request_id, initiated.json()["version"])
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == RequestStatus.TERMINATED.value
    assert confirmed.json()["closed_at"] is not None, "终止是终态，必须带关单时间"

    released = await _release_row(request_id)
    assert released is not None, "确认终止必须留下 RELEASE 流水"
    assert int(released.amount) == SUBMITTED_AMOUNT_FEN, "释放金额 = 流水算出来的还占着的预留"
    reserved_after, _ = await _budget_state(world.budgets[0].hex)
    assert reserved_after == 0, "预留必须归零（实付小于预留时显式释放）"
    assert "REQUEST_TERMINATED" in await _event_types(request_id)


async def test_awarded_termination_full_path(world: World) -> None:
    """AWARDED 也能终止：定标之后、下单之前的需求变化走这里。"""
    request = await _drive_to_awarded(world)
    request_id = request["id"]

    initiated = await _initiate(world.procurement, request_id)
    assert initiated.status_code == 200, initiated.text

    confirmed = await _confirm(world.finance, request_id, initiated.json()["version"])
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == RequestStatus.TERMINATED.value


# ================================================================ 2. 守卫


async def test_ordered_cannot_be_terminated(world: World) -> None:
    """**ORDERED 不可终止**（口径⑤拍板：已给供应商发单，涉及对外义务）。"""
    awarded = await _drive_to_awarded(world)
    request_id = awarded["id"]

    from tests.test_api_fulfillment import _place_order

    placed = await _place_order(world.procurement, request_id, awarded["version"])
    assert placed.status_code == 201, placed.text

    refused = await _initiate(world.procurement, request_id)
    assert refused.status_code == 409, refused.text
    assert "不能发起终止" in refused.json()["error"]["message"]


async def test_only_procurement_can_initiate(world: World) -> None:
    """发起只留给采购：财务（走确认）与申请人都不该能发起 → **403**。"""
    request = await _drive_to_sourcing(world)
    request_id = request["id"]

    finance = await _initiate(world.finance, request_id)
    assert finance.status_code == 403, finance.text
    requester = await _initiate(world.requester, request_id)
    assert requester.status_code == 403, requester.text
    # 被拒的发起**什么都没写**：时间线里没有发起事件
    assert "REQUEST_TERMINATION_REQUESTED" not in await _event_types(request_id)


async def test_confirm_without_initiation_conflicts(world: World) -> None:
    """两步操作的第二步不能跳过第一步：没有发起事件，确认 → **409**。"""
    request = await _drive_to_sourcing(world)
    request_id = request["id"]

    skipped = await _confirm(world.finance, request_id, request["version"])
    assert skipped.status_code == 409, skipped.text
    assert "发起" in skipped.json()["error"]["message"]


async def test_duplicate_initiation_conflicts_and_replay_is_stable(world: World) -> None:
    """挂起中的发起只有一个出口（财务确认）：换键重复发起 → 409；
    同键重放 → 200 且**不重复写事件**（幂等）。"""
    request = await _drive_to_sourcing(world)
    request_id = request["id"]

    key = uuid.uuid4().hex
    first = await world.procurement.post(
        f"/api/v1/requests/{request_id}/termination",
        json={"reason": "需求取消"},
        headers={"Idempotency-Key": key},
    )
    assert first.status_code == 200, first.text

    replay = await world.procurement.post(
        f"/api/v1/requests/{request_id}/termination",
        json={"reason": "需求取消"},
        headers={"Idempotency-Key": key},
    )
    assert replay.status_code == 200, replay.text
    assert replay.json() == first.json(), "重放返回第一次的响应"

    again = await _initiate(world.procurement, request_id, reason="换个说法")
    assert again.status_code == 409, again.text

    initiations = [
        event_type
        for event_type in await _event_types(request_id)
        if event_type == "REQUEST_TERMINATION_REQUESTED"
    ]
    assert len(initiations) == 1, "同键重放不得再写一条发起事件"


async def test_terminated_is_terminal(world: World) -> None:
    """终止之后再确认 / 再发起 → 都是 **409**：终态没有出口。"""
    request = await _drive_to_sourcing(world)
    request_id = request["id"]

    initiated = await _initiate(world.procurement, request_id)
    assert initiated.status_code == 200, initiated.text
    confirmed = await _confirm(world.finance, request_id, initiated.json()["version"])
    assert confirmed.status_code == 200, confirmed.text

    again_confirm = await _confirm(world.finance, request_id, confirmed.json()["version"])
    assert again_confirm.status_code == 409, again_confirm.text
    again_initiate = await _initiate(world.procurement, request_id)
    assert again_initiate.status_code == 409, again_initiate.text


# ============================ D1 与终止通知（2A.7 / 2A.8，2026-12-22） ============================


async def _quote(world: World, request_id: str, supplier_id: str, amount_fen: int):
    return await world.procurement.post(
        f"/api/v1/requests/{request_id}/quotations",
        json={"supplier_id": supplier_id, "amount_fen": amount_fen},
    )


async def test_pending_termination_blocks_commercial_actions(world: World) -> None:
    """D1（2026-12-22 拍板）：挂起中的终止冻结登记/更正报价与定标 → 409 TERMINATION_PENDING。

    取代原"发起不阻塞"口径（RISKS #44 同步改写）：对着一张要关掉的
    单子继续投入是浪费，也会让财务确认后的账面出现"刚定标就被终止"。
    """
    request = await _drive_to_sourcing(world)
    request_id = request["id"]
    supplier_a = await world.add_supplier("甲")
    supplier_b = await world.add_supplier("乙")
    first = await _quote(world, request_id, supplier_a["id"], 2_000)
    assert first.status_code == 201, first.text

    initiated = await _initiate(world.procurement, request_id)
    assert initiated.status_code == 200, initiated.text

    blocked_quote = await _quote(world, request_id, supplier_b["id"], 2_100)
    assert blocked_quote.status_code == 409, blocked_quote.text
    assert blocked_quote.json()["error"]["code"] == "TERMINATION_PENDING"

    blocked_correct = await world.procurement.post(
        f"/api/v1/requests/{request_id}/quotations/{first.json()['id']}/correct",
        json={"amount_fen": 1_900},
    )
    assert blocked_correct.status_code == 409, blocked_correct.text
    assert blocked_correct.json()["error"]["code"] == "TERMINATION_PENDING"

    blocked_award = await world.procurement.post(
        f"/api/v1/requests/{request_id}/award",
        json={"supplier_id": supplier_a["id"], "version": initiated.json()["version"]},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert blocked_award.status_code == 409, blocked_award.text
    assert blocked_award.json()["error"]["code"] == "TERMINATION_PENDING"


async def test_pending_termination_blocks_order(world: World) -> None:
    """AWARDED 单挂起终止后下单 → 409 TERMINATION_PENDING（确认前的最后一道资金闸）。"""
    awarded = await _drive_to_awarded(world)
    request_id = awarded["id"]

    initiated = await _initiate(world.procurement, request_id)
    assert initiated.status_code == 200, initiated.text

    from tests.test_api_fulfillment import _place_order

    blocked = await _place_order(
        world.procurement, request_id, initiated.json()["version"]
    )
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["error"]["code"] == "TERMINATION_PENDING"


async def test_termination_notifies_finance_then_requester(world: World) -> None:
    """2A.7：发起终止 → **财务**收到待确认通知；确认终止 → **申请人**收到已终止通知。"""
    request = await _drive_to_sourcing(world)
    request_id = request["id"]

    initiated = await _initiate(world.procurement, request_id)
    assert initiated.status_code == 200, initiated.text

    finance_feed = (
        await world.finance.get("/api/v1/event-notifications?after_seq=0")
    ).json()
    finance_types = [item["event_type"] for item in finance_feed["items"]]
    assert "REQUEST_TERMINATION_REQUESTED" in finance_types, finance_types
    entry = next(
        item
        for item in finance_feed["items"]
        if item["event_type"] == "REQUEST_TERMINATION_REQUESTED"
    )
    assert entry["thread_id"] == request_id
    assert entry["status"] == "NEEDS_ATTENTION"

    # 申请人**不收**"发起"通知（那是给财务的动作项）；确认后才收"已终止"
    requester_feed = (
        await world.requester.get("/api/v1/event-notifications?after_seq=0")
    ).json()
    assert "REQUEST_TERMINATION_REQUESTED" not in [
        item["event_type"] for item in requester_feed["items"]
    ]

    confirmed = await _confirm(world.finance, request_id, initiated.json()["version"])
    assert confirmed.status_code == 200, confirmed.text

    requester_after = (
        await world.requester.get(
            f"/api/v1/event-notifications?after_seq={requester_feed['next_seq']}"
        )
    ).json()
    new_types = [item["event_type"] for item in requester_after["items"]]
    assert "REQUEST_TERMINATED" in new_types, new_types
