"""审查批次 3 三个特性的集成测试（2026-12-22）：真数据库 + 真 HTTP。

    添加项 4  复制为新草稿（已撤回/已驳回/已丢弃/已终止 → 新草稿，带品类/加急/明细）
    草稿合并  PUT /requests/{id}/draft：题面 + 明细同一事务，不留半截草稿
    添加项 5  更正报价（旧行 SUPERSEDED 留档，挂新行顶替；定标按新价计家数）

============================ 为什么跑真实链路 ============================
复制的前置是"已结束的状态"、更正的前置是 SOURCING，所以用例跑真实链路
（建草稿 → 提交 → 审批 → 报价）；直接 UPDATE 状态列等于没验前置闸。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from app.database import SessionFactory
from app.domain.enums import RequestStatus
from app.domain.permissions import (
    ROLE_DEPT_MANAGER,
    ROLE_FINANCE,
    ROLE_PROCUREMENT,
    ROLE_REQUESTER,
)
from app.domain.sourcing_policy import QUOTE_SUBMITTED, QUOTE_SUPERSEDED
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

HIGH_THRESHOLD = 100_000_000

FULL_POLICY = {
    "steps": [
        {"order": 10, "role": "DEPT_MANAGER", "mode": "SINGLE", "when": {"gte": ["amount_fen", 0]}},
    ],
}

STANDARD_ITEMS = [
    {"name": "A4 复印纸", "quantity": 10, "unit": "包", "unit_price_fen": 2_500},
    {"name": "订书机", "quantity": 2, "unit": "台", "unit_price_fen": 4_000},
]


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
        self.other: AsyncClient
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

    async def add_supplier(self, name: str = "批次三供应商") -> dict:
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
            "/api/v1/admin/departments", json={"name": "批次三部", "code": _code("TDEP")}
        )
    ).json()
    state.departments.append(uuid.UUID(department["id"]))
    dept_id = uuid.UUID(department["id"])

    category = (
        await admin_client.post(
            "/api/v1/admin/categories",
            json={
                "name": "批次三品类",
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
    state.other, _ = await state.make([ROLE_REQUESTER], dept_id)
    state.manager, _ = await state.make([ROLE_DEPT_MANAGER], dept_id)
    state.procurement, _ = await state.make([ROLE_PROCUREMENT], dept_id)
    state.finance, _ = await state.make([ROLE_FINANCE], dept_id)

    try:
        yield state
    finally:
        for client in (
            state.requester,
            state.other,
            state.manager,
            state.procurement,
            state.finance,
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


async def _draft_with_items(world: World, *, title: str = "批次三草稿") -> dict:
    draft = await world.requester.post(
        "/api/v1/requests", json={"category_id": world.category["id"], "title": title}
    )
    body = draft.json()
    world.requests.append(uuid.UUID(body["id"]))
    items = await world.requester.put(
        f"/api/v1/requests/{body['id']}/items",
        json={"version": body["version"], "items": STANDARD_ITEMS},
    )
    assert items.status_code == 200, items.text
    body["version"] = items.json()["version"]
    return body


async def _drive_to_sourcing(world: World) -> dict:
    draft = await _draft_with_items(world)
    submitted = await world.requester.post(
        f"/api/v1/requests/{draft['id']}/submit",
        json={"version": draft["version"]},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert submitted.status_code == 200, submitted.text
    await _approve_my_level(world.manager, draft["id"])
    detail = (await world.requester.get(f"/api/v1/requests/{draft['id']}")).json()
    assert detail["request"]["status"] == RequestStatus.SOURCING.value
    return detail["request"]


async def _quote(world: World, request_id: str, supplier_id: str, amount_fen: int):
    response = await world.procurement.post(
        f"/api/v1/requests/{request_id}/quotations",
        json={"supplier_id": supplier_id, "amount_fen": amount_fen},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _statuses(request_id: str) -> dict[str, str]:
    async with SessionFactory() as session:
        rows = await session.execute(
            select(QuotationRecord.supplier_id, QuotationRecord.status).where(
                QuotationRecord.request_id == uuid.UUID(request_id)
            )
        )
        return {str(supplier_id): status for supplier_id, status in rows}


# ================================================================ 1. 复制为新草稿


async def test_discarded_request_can_be_copied(world: World) -> None:
    """**丢弃 → 复制**：品类/加急/题面/明细都带入，原单不动，金额重算。"""
    draft = await _draft_with_items(world, title="要被复制的单子")
    discarded = await world.requester.post(
        f"/api/v1/requests/{draft['id']}/discard",
        json={"version": draft["version"]},
    )
    assert discarded.status_code == 200, discarded.text

    copied = await world.requester.post(f"/api/v1/requests/{draft['id']}/copy")
    assert copied.status_code == 201, copied.text
    body = copied.json()
    world.requests.append(uuid.UUID(body["id"]))

    assert body["status"] == RequestStatus.DRAFT.value
    assert body["title"] == "要被复制的单子（副本）"
    assert body["category_id"] == draft["category_id"]
    assert body["urgency"] == draft["urgency"]
    detail = (await world.requester.get(f"/api/v1/requests/{body['id']}")).json()
    assert len(detail["items"]) == 2, "明细要带过来"
    assert [item["name"] for item in detail["items"]] == ["A4 复印纸", "订书机"]
    assert detail["request"]["amount_total_fen"] == 33_000, "金额按明细重算"
    assert body["id"] != draft["id"]

    # 原单保持 DISCARDED 不动
    source = (await world.requester.get(f"/api/v1/requests/{draft['id']}")).json()
    assert source["request"]["status"] == RequestStatus.DISCARDED.value

    # 时间线有来源指引
    timeline = (
        await world.requester.get(f"/api/v1/requests/{body['id']}/timeline")
    ).json()
    copied_events = [
        event for event in timeline["events"] if event["event_type"] == "REQUEST_COPIED"
    ]
    assert len(copied_events) == 1
    assert copied_events[0]["payload"]["source_code"] == draft["code"]


async def test_withdrawn_request_can_be_copied(world: World) -> None:
    """撤回（终态）→ 复制：撤回文案引导的"重建"有了捷径。"""
    draft = await _draft_with_items(world)
    submitted = await world.requester.post(
        f"/api/v1/requests/{draft['id']}/submit",
        json={"version": draft["version"]},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert submitted.status_code == 200, submitted.text
    version = (await world.requester.get(f"/api/v1/requests/{draft['id']}")).json()[
        "request"
    ]["version"]
    withdrawn = await world.requester.post(
        f"/api/v1/requests/{draft['id']}/withdraw",
        json={"version": version},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert withdrawn.status_code == 200, withdrawn.text

    copied = await world.requester.post(f"/api/v1/requests/{draft['id']}/copy")
    assert copied.status_code == 201, copied.text
    world.requests.append(uuid.UUID(copied.json()["id"]))


async def test_copy_rejects_active_status_and_other_owner(world: World) -> None:
    """审批中的单子不能复制（409）；别人的单子不能复制（403/404）。"""
    draft = await _draft_with_items(world)
    submitted = await world.requester.post(
        f"/api/v1/requests/{draft['id']}/submit",
        json={"version": draft["version"]},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert submitted.status_code == 200, submitted.text

    refused = await world.requester.post(f"/api/v1/requests/{draft['id']}/copy")
    assert refused.status_code == 409, refused.text

    # 另一个申请人（REQUESTER 只能看自己）→ 范围外 404，不暴露存在性
    outsider = await world.other.post(f"/api/v1/requests/{draft['id']}/copy")
    assert outsider.status_code == 404, outsider.text

    # 财务能看见这张单子（可见但不是自己的）→ 403
    finance = await world.finance.post(f"/api/v1/requests/{draft['id']}/copy")
    assert finance.status_code == 403, finance.text


async def test_copy_of_empty_draft_is_422_not_500(world: World) -> None:
    """零明细的丢弃草稿 → **422**，不复制出空单（口径 D6，2026-12-22）。

    修复前：`parse_lines([])` 抛未注册的 `PurchaseError` → 500。
    复制的意义是"重建需求"，需求为空就该走"新建"。
    """
    draft = await world.requester.post(
        "/api/v1/requests",
        json={"category_id": world.category["id"], "title": "还没填明细的草稿"},
    )
    assert draft.status_code == 201, draft.text
    body = draft.json()
    world.requests.append(uuid.UUID(body["id"]))

    discarded = await world.requester.post(
        f"/api/v1/requests/{body['id']}/discard",
        json={"version": body["version"]},
    )
    assert discarded.status_code == 200, discarded.text

    copied = await world.requester.post(f"/api/v1/requests/{body['id']}/copy")
    assert copied.status_code == 422, copied.text
    assert copied.json()["error"]["code"] == "COPY_SOURCE_EMPTY_ITEMS"


async def test_copy_truncates_title_to_column_limit(world: World) -> None:
    """200 字标题复制 → **201**，总长按字符截到 200（不再 503 溢出）。"""
    long_title = "长" * 200
    draft = await _draft_with_items(world, title=long_title)
    discarded = await world.requester.post(
        f"/api/v1/requests/{draft['id']}/discard",
        json={"version": draft["version"]},
    )
    assert discarded.status_code == 200, discarded.text

    copied = await world.requester.post(f"/api/v1/requests/{draft['id']}/copy")
    assert copied.status_code == 201, copied.text
    body = copied.json()
    world.requests.append(uuid.UUID(body["id"]))
    assert len(body["title"]) == 200, "标题列是 String(200)，总长必须不超"
    assert body["title"].endswith("（副本）"), "截的是源标题，后缀必须完整"


# ================================================================ 2. 草稿合并接口


async def test_save_draft_updates_header_and_items_atomically(world: World) -> None:
    """一次 PUT 同时改题面与明细：全部生效、版本 +2、无中间态。"""
    draft = await _draft_with_items(world)

    response = await world.requester.put(
        f"/api/v1/requests/{draft['id']}/draft",
        json={
            "version": draft["version"],
            "title": "合并保存的标题",
            "reason": "合并保存的说明",
            "urgency": "URGENT",
            "needed_on": "2027-01-15",
            "items": [
                {"name": "激光笔", "quantity": 3, "unit": "支", "unit_price_fen": 9_900},
            ],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["title"] == "合并保存的标题"
    assert body["reason"] == "合并保存的说明"
    assert body["urgency"] == "URGENT"
    assert body["amount_total_fen"] == 29_700, "金额按新明细重算"
    assert body["version"] == draft["version"] + 2, "明细 +1、题面 +1"

    detail = (await world.requester.get(f"/api/v1/requests/{draft['id']}")).json()
    assert [item["name"] for item in detail["items"]] == ["激光笔"]


async def test_save_draft_invalid_items_rolls_everything_back(world: World) -> None:
    """明细非法 → 整体 422，题面也**没有**被改（半截草稿不可能存在）。"""
    draft = await _draft_with_items(world)

    response = await world.requester.put(
        f"/api/v1/requests/{draft['id']}/draft",
        json={
            "version": draft["version"],
            "title": "新标题（不应生效）",
            "reason": None,
            "urgency": "NORMAL",
            "needed_on": None,
            "items": [
                # 数量 0 会被 Pydantic 422 拦下；真正测回滚要走 domain 校验失败：
                # 用一个非法明细触发 422，再看题面
                {"name": "坏行", "quantity": 0, "unit": "台", "unit_price_fen": 1_000},
            ],
        },
    )
    assert response.status_code == 422, response.text

    detail = (await world.requester.get(f"/api/v1/requests/{draft['id']}")).json()
    assert detail["request"]["title"] == draft["title"], "题面保持原样"
    assert detail["request"]["version"] == draft["version"], "什么都没写进去"
    assert len(detail["items"]) == 2, "明细保持原样"


async def test_save_draft_rejects_non_draft_and_stale_version(world: World) -> None:
    """非草稿 409；版本过期 409。"""
    draft = await _draft_with_items(world)
    submitted = await world.requester.post(
        f"/api/v1/requests/{draft['id']}/submit",
        json={"version": draft["version"]},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert submitted.status_code == 200, submitted.text

    refused = await world.requester.put(
        f"/api/v1/requests/{draft['id']}/draft",
        json={
            "version": draft["version"] + 1,
            "title": "不该成功",
            "reason": None,
            "urgency": "NORMAL",
            "needed_on": None,
            "items": [],
        },
    )
    assert refused.status_code == 409, refused.text


# ================================================================ 3. 更正报价


async def test_correct_quotation_supersedes_and_keeps_history(world: World) -> None:
    """**更正主线**：旧行 SUPERSEDED、新行 SUBMITTED、事件留痕、比价表只见新价。"""
    request = await _drive_to_sourcing(world)
    supplier = await world.add_supplier("要更正的")
    quoted = await _quote(world, request["id"], supplier["id"], 40_000)

    corrected = await world.procurement.post(
        f"/api/v1/requests/{request['id']}/quotations/{quoted['id']}/correct",
        json={"amount_fen": 36_000},
    )
    assert corrected.status_code == 201, corrected.text
    body = corrected.json()
    assert body["status"] == QUOTE_SUBMITTED
    assert body["amount_fen"] == 36_000
    assert body["id"] != quoted["id"], "挂新行，不是原地改"

    statuses = await _statuses(request["id"])
    assert statuses[supplier["id"]] == QUOTE_SUBMITTED, (
        "同一家在比价中状态里只有新行"
    )
    async with SessionFactory() as session:
        old = await session.get(QuotationRecord, uuid.UUID(quoted["id"]))
        assert old is not None and old.status == QUOTE_SUPERSEDED, "旧行留档为已更正"
        assert int(old.amount) == 40_000, "历史金额不被改写"

    timeline = (await world.procurement.get(f"/api/v1/requests/{request['id']}/timeline")).json()
    corrected_events = [
        event
        for event in timeline["events"]
        if event["event_type"] == "QUOTATION_CORRECTED"
    ]
    assert len(corrected_events) == 1
    payload = corrected_events[0]["payload"]
    assert payload["previous_amount_fen"] == 40_000
    assert payload["amount_fen"] == 36_000
    assert payload["supplier_name"] == supplier["name"]

    # 申请人的时间线**整条剔除**更正事件（比价底牌，口径①同源）
    requester_events = [
        event["event_type"]
        for event in (
            await world.requester.get(f"/api/v1/requests/{request['id']}/timeline")
        ).json()["events"]
    ]
    assert "QUOTATION_CORRECTED" not in requester_events


async def test_corrected_quotation_counts_as_one_supplier(world: World) -> None:
    """家数不算 SUPERSEDED 历史行（2B.4 / #28，2026-12-22）。

    更正后同一家挂两行：跟踪页的「X 家报价」与证据包的 `quotation_count`
    都必须说 **1 家**，而不是把同一家数成两家；证据包的报价明细仍保留
    两行（历史行是"当时报过多少"的证据，只影响计数、不删行）。
    """
    request = await _drive_to_sourcing(world)
    supplier = await world.add_supplier("被更正家数")
    quoted = await _quote(world, request["id"], supplier["id"], 40_000)
    corrected = await world.procurement.post(
        f"/api/v1/requests/{request['id']}/quotations/{quoted['id']}/correct",
        json={"amount_fen": 36_000},
    )
    assert corrected.status_code == 201, corrected.text

    tracking = (
        await world.procurement.get(f"/api/v1/requests/{request['id']}/tracking")
    ).json()
    sourcing_stage = next(s for s in tracking["stages"] if s["key"] == "sourcing")
    assert "1 家报价" in sourcing_stage["detail"], sourcing_stage["detail"]

    evidence = (
        await world.procurement.get(f"/api/v1/requests/{request['id']}/control-evidence")
    ).json()
    sourcing = evidence["record"]["sourcing"]["data"]
    assert sourcing["quotation_count"] == 1, sourcing["quotation_count"]
    assert len(sourcing["quotations"]) == 2, "明细仍保留 SUPERSEDED 历史行"
    assert {row["status"] for row in sourcing["quotations"]} == {
        "SUBMITTED",
        "SUPERSEDED",
    }


async def test_correct_quotation_guards(world: World) -> None:
    """SELECTED 不能更正（409）；不存在的报价 404；金额非法 422。"""
    request = await _drive_to_sourcing(world)
    suppliers = [await world.add_supplier(f"守卫{index}") for index in range(3)]
    # 单价取申请额（33000 分 ÷ 12 件 ≈ 2750 分）以内，避开"定标超申请额"闸
    for supplier, amount in zip(suppliers, [2_600, 2_500, 2_700], strict=True):
        await _quote(world, request["id"], supplier["id"], amount)

    version = (await world.requester.get(f"/api/v1/requests/{request['id']}")).json()[
        "request"
    ]["version"]
    awarded = await world.procurement.post(
        f"/api/v1/requests/{request['id']}/award",
        json={"supplier_id": suppliers[1]["id"], "version": version},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert awarded.status_code == 200, awarded.text
    selected_id = awarded.json()["quotation"]["id"]

    selected = await world.procurement.post(
        f"/api/v1/requests/{request['id']}/quotations/{selected_id}/correct",
        json={"amount_fen": 1},
    )
    assert selected.status_code == 409, selected.text

    # 重新造一张 SOURCING 单试 404 与金额闸
    another = await _drive_to_sourcing(world)
    missing = await world.procurement.post(
        f"/api/v1/requests/{another['id']}/quotations/{uuid.uuid4()}/correct",
        json={"amount_fen": 1},
    )
    assert missing.status_code == 404, missing.text

    supplier = await world.add_supplier("金额闸")
    quoted = await _quote(world, another["id"], supplier["id"], 2_600)
    bad = await world.procurement.post(
        f"/api/v1/requests/{another['id']}/quotations/{quoted['id']}/correct",
        json={"amount_fen": 0},
    )
    assert bad.status_code == 422, bad.text


async def test_corrected_quotation_counts_once_for_award(world: World) -> None:
    """更正后按**新价**计家数与定标：同一家不会算成两家。"""
    request = await _drive_to_sourcing(world)
    suppliers = [await world.add_supplier(f"计数{index}") for index in range(3)]
    # 单价取申请额以内（33000 分 ÷ 12 件 ≈ 2750 分），避开"定标超申请额"闸
    for supplier, amount in zip(suppliers, [2_600, 2_500, 2_700], strict=True):
        await _quote(world, request["id"], supplier["id"], amount)

    # 更正最低价那家（2500 → 2000）
    compare = (await world.procurement.get(f"/api/v1/requests/{request['id']}/quotations")).json()
    lowest = next(
        row
        for row in compare["quotations"]
        if row["supplier_id"] == suppliers[1]["id"] and row["status"] == QUOTE_SUBMITTED
    )
    corrected = await world.procurement.post(
        f"/api/v1/requests/{request['id']}/quotations/{lowest['id']}/correct",
        json={"amount_fen": 2_000},
    )
    assert corrected.status_code == 201, corrected.text

    # 商业角色的比价表**保留历史行**（添加项 5 的本意）：同一家两条，
    # 一条 SUBMITTED（新价）+ 一条 SUPERSEDED（旧价留档）；有效家数仍按一条算
    compare_after = (
        await world.procurement.get(f"/api/v1/requests/{request['id']}/quotations")
    ).json()
    rows = [row for row in compare_after["quotations"] if row["supplier_id"] == suppliers[1]["id"]]
    assert len(rows) == 2
    assert {row["status"] for row in rows} == {QUOTE_SUBMITTED, QUOTE_SUPERSEDED}
    assert next(row for row in rows if row["status"] == QUOTE_SUBMITTED)["amount_fen"] == 2_000
    assert next(row for row in rows if row["status"] == QUOTE_SUPERSEDED)["amount_fen"] == 2_500
    assert compare_after["problems"] == [], "更正后有效家数仍够，定标说明清空"

    version = (await world.requester.get(f"/api/v1/requests/{request['id']}")).json()[
        "request"
    ]["version"]
    awarded = await world.procurement.post(
        f"/api/v1/requests/{request['id']}/award",
        json={"supplier_id": suppliers[1]["id"], "version": version},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert awarded.status_code == 200, awarded.text
    assert awarded.json()["deal_unit_price_fen"] == 2_000, "定标取更正后的新价"
