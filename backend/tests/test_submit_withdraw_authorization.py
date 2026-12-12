"""提交/撤回的 owner 授权边界（2026-12-04 P1 修复，TDD 先行）。

修复前：正式提交/撤回（「_do_transition」）只做可见范围读取 + 状态机检查，
可见范围大的角色（如 FINANCE 看全公司）可以提交、撤回**别人的**申请——
预演（submission-preview）403、正式 200，两套语义分裂。
本套用例钉住四道语义：
  - 可见但非本人：403（与 submission-preview / discard 同源同码）；
  - 范围外：404（不暴露存在性）；
  - 本人：200；
  - 拒绝路径行级快照一字不变（无状态推进/事件/审批流/任务/预算流水/幂等占位）；
    本人撤回则必须把预算预留释放回提交前基线。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from app.database import SessionFactory

pytestmark = pytest.mark.integration

_TABLES = (
    "purchase_requests",
    "purchase_items",
    "request_events",
    "approval_flows",
    "approval_tasks",
    "budget_transactions",
    "budgets",
    "idempotency_records",
)


async def _snapshot() -> dict[str, str]:
    async with SessionFactory() as session:
        out: dict[str, str] = {}
        for table in _TABLES:
            out[table] = await session.scalar(
                text(
                    f"select coalesce(jsonb_agg(to_jsonb(x) order by x.id), '[]'::jsonb)::text "
                    f"from {table} x"
                ),
            )
        return out


async def _create_draft_with_item(world) -> tuple[str, int, int]:
    response = await world.requester.post(
        "/api/v1/requests",
        json={"category_id": world.category_id, "title": "owner 授权-快照用例"},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    request_id, version = body["id"], body["version"]
    items = await world.requester.put(
        f"/api/v1/requests/{request_id}/items",
        json={
            "version": version,
            "items": [
                {"name": "owner 授权物料", "quantity": 1, "unit": "台", "unit_price_fen": 120_000},
            ],
        },
    )
    assert items.status_code == 200, items.text
    return request_id, items.json()["version"], 120_000


async def _submit(client, request_id: str, version: int):
    return await client.post(
        f"/api/v1/requests/{request_id}/submit",
        headers={"Idempotency-Key": str(uuid.uuid4())},
        json={"version": version},
    )


async def _withdraw(client, request_id: str, version: int):
    return await client.post(
        f"/api/v1/requests/{request_id}/withdraw",
        headers={"Idempotency-Key": str(uuid.uuid4())},
        json={"version": version},
    )


async def test_finance_submit_other_owner_draft_403(rejection_world) -> None:
    world = rejection_world
    request_id, version, _ = await _create_draft_with_item(world)
    before = await _snapshot()

    response = await _submit(world.finance, request_id, version)
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "FORBIDDEN"

    after = await _snapshot()
    assert after == before  # 拒绝后业务数据一字未变（含状态/事件/审批/预算/幂等占位）


async def test_out_of_scope_requester_submit_404(rejection_world) -> None:
    world = rejection_world
    request_id, version, _ = await _create_draft_with_item(world)
    dept = await world.admin.post(
        "/api/v1/admin/departments",
        json={"name": "owner 授权-外部部门", "code": "t-OWN-" + uuid.uuid4().hex[:8]},
    )
    assert dept.status_code in (200, 201), dept.text
    other, _ = await world.make_user(["REQUESTER"], dept.json()["id"])
    before = await _snapshot()

    response = await _submit(other, request_id, version)
    assert response.status_code == 404, response.text

    after = await _snapshot()
    assert after == before


async def test_owner_submit_200_enters_approval(rejection_world) -> None:
    world = rejection_world
    request_id, version, _ = await _create_draft_with_item(world)

    response = await _submit(world.requester, request_id, version)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "IN_APPROVAL"


async def test_finance_withdraw_other_in_approval_403(rejection_world) -> None:
    world = rejection_world
    request_id, version, _ = await _create_draft_with_item(world)
    submitted = await _submit(world.requester, request_id, version)
    assert submitted.status_code == 200, submitted.text
    withdrawn_version = submitted.json()["version"]
    before = await _snapshot()

    response = await _withdraw(world.finance, request_id, withdrawn_version)
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "FORBIDDEN"

    after = await _snapshot()
    assert after == before  # 预算预留、审批任务、状态都不许被外人动


async def test_owner_withdraw_releases_reservation(rejection_world) -> None:
    world = rejection_world
    request_id, version, amount_fen = await _create_draft_with_item(world)
    before_budgets = (await _snapshot())["budgets"]

    submitted = await _submit(world.requester, request_id, version)
    assert submitted.status_code == 200, submitted.text
    mid_budgets = (await _snapshot())["budgets"]
    assert mid_budgets != before_budgets  # 提交确实写入预留，证明比对有效

    withdrawn = await _withdraw(world.requester, request_id, submitted.json()["version"])
    assert withdrawn.status_code == 200, withdrawn.text
    assert withdrawn.json()["status"] == "WITHDRAWN"

    after_budgets = (await _snapshot())["budgets"]
    assert after_budgets == before_budgets  # 预留精确释放回提交前基线（含流水对冲）


async def test_owner_withdraw_cancels_open_approval(rejection_world) -> None:
    world = rejection_world
    request_id, version, _ = await _create_draft_with_item(world)
    submitted = await _submit(world.requester, request_id, version)
    assert submitted.status_code == 200, submitted.text

    withdrawn = await _withdraw(world.requester, request_id, submitted.json()["version"])
    assert withdrawn.status_code == 200, withdrawn.text
    assert withdrawn.json()["status"] == "WITHDRAWN"

    async with SessionFactory() as session:
        flow_status = await session.scalar(
            text("select status from approval_flows where request_id = :rid"),
            {"rid": request_id},
        )
        assert flow_status == "CANCELLED"
        pending_tasks = await session.scalar(
            text("select count(*) from approval_tasks where request_id = :rid and status = 'PENDING'"),
            {"rid": request_id},
        )
        assert pending_tasks == 0

    tracking = await world.requester.get(f"/api/v1/requests/{request_id}/tracking")
    assert tracking.status_code == 200, tracking.text
    overall = tracking.json()["stages"][0]
    assert overall["state"] == "异常阻塞"
