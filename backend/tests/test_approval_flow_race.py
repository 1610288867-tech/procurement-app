"""审批收尾的条件更新失败与重复处理必须保持零部分写入。"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import text

from app.database import SessionFactory
from app.infrastructure.repositories.approval_repo import ApprovalRepository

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
    "policy_deviation_snapshots",
)


async def _snapshot() -> dict[str, str]:
    async with SessionFactory() as session:
        out: dict[str, str] = {}
        for table in _TABLES:
            out[table] = await session.scalar(
                text(
                    "select coalesce(jsonb_agg(to_jsonb(x) order by x.id), '[]'::jsonb)::text "
                    f"from {table} x"
                ),
            )
        return out


async def _submit(world) -> tuple[str, str, int]:
    created = await world.requester.post(
        "/api/v1/requests",
        json={"category_id": world.category_id, "title": "审批收尾竞态用例"},
    )
    assert created.status_code == 201, created.text
    request_id = created.json()["id"]
    version = created.json()["version"]
    items = await world.requester.put(
        f"/api/v1/requests/{request_id}/items",
        json={
            "version": version,
            "items": [
                {
                    "name": "审批收尾物料",
                    "quantity": 1,
                    "unit": "台",
                    "unit_price_fen": 120_000,
                }
            ],
        },
    )
    assert items.status_code == 200, items.text
    submitted = await world.requester.post(
        f"/api/v1/requests/{request_id}/submit",
        headers={"Idempotency-Key": uuid.uuid4().hex},
        json={"version": items.json()["version"]},
    )
    assert submitted.status_code == 200, submitted.text
    todo = await world.manager.get("/api/v1/approvals/tasks")
    assert todo.status_code == 200, todo.text
    task = next(
        row for row in todo.json()["items"] if row["request"]["id"] == request_id
    )
    return request_id, task["task"]["id"], task["task"]["version"]


async def test_reject_rolls_back_when_complete_flow_condition_fails(
    rejection_world,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """驳回收尾失败不能推进主单、释放预算或留下新事件。"""
    request_id, task_id, version = await _submit(rejection_world)
    before = await _snapshot()

    async def complete_flow_returns_false(*args: object, **kwargs: object) -> bool:
        return False

    with monkeypatch.context() as patched:
        patched.setattr(
            ApprovalRepository,
            "complete_flow",
            complete_flow_returns_false,
        )
        response = await rejection_world.manager.post(
            f"/api/v1/approvals/tasks/{task_id}/reject",
            json={"version": version, "comment": "并发驳回失败"},
        )

    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "CONFLICT"
    assert await _snapshot() == before

    retry = await rejection_world.manager.post(
        f"/api/v1/approvals/tasks/{task_id}/reject",
        json={"version": version, "comment": "并发驳回失败"},
    )
    assert retry.status_code == 200, retry.text
    after_retry = await _snapshot()

    duplicate = await rejection_world.manager.post(
        f"/api/v1/approvals/tasks/{task_id}/reject",
        json={"version": version, "comment": "重复驳回"},
    )
    assert duplicate.status_code == 409, duplicate.text
    assert await _snapshot() == after_retry


async def test_final_approval_rolls_back_when_complete_flow_condition_fails(
    rejection_world,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """最终通过收尾失败不能推进主单或留下新事件/投影。"""
    request_id, task_id, version = await _submit(rejection_world)
    before = await _snapshot()

    async def complete_flow_returns_false(*args: object, **kwargs: object) -> bool:
        return False

    with monkeypatch.context() as patched:
        patched.setattr(
            ApprovalRepository,
            "complete_flow",
            complete_flow_returns_false,
        )
        response = await rejection_world.manager.post(
            f"/api/v1/approvals/tasks/{task_id}/approve",
            json={"version": version, "comment": "并发收尾失败"},
        )

    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "CONFLICT"
    assert await _snapshot() == before

    retry = await rejection_world.manager.post(
        f"/api/v1/approvals/tasks/{task_id}/approve",
        json={"version": version, "comment": "并发收尾失败"},
    )
    assert retry.status_code == 200, retry.text
    assert retry.json()["request_status"] == "SOURCING"
    after_retry = await _snapshot()

    duplicate = await rejection_world.manager.post(
        f"/api/v1/approvals/tasks/{task_id}/approve",
        json={"version": version, "comment": "重复收尾"},
    )
    assert duplicate.status_code == 409, duplicate.text
    assert await _snapshot() == after_retry


async def test_duplicate_reject_has_no_second_side_effect(rejection_world) -> None:
    """同一任务重复驳回时，条件更新应拒绝第二次处理。"""
    _, task_id, version = await _submit(rejection_world)
    first = await rejection_world.manager.post(
        f"/api/v1/approvals/tasks/{task_id}/reject",
        json={"version": version, "comment": "驳回"},
    )
    assert first.status_code == 200, first.text
    after_first = await _snapshot()

    duplicate = await rejection_world.manager.post(
        f"/api/v1/approvals/tasks/{task_id}/reject",
        json={"version": version, "comment": "重复驳回"},
    )
    assert duplicate.status_code == 409, duplicate.text
    assert await _snapshot() == after_first


async def test_concurrent_approvals_keep_one_side_effect(rejection_world) -> None:
    """两个客户端同时通过同一任务，只有一个业务副作用。"""
    _, task_id, version = await _submit(rejection_world)
    responses = await asyncio.gather(
        rejection_world.manager.post(
            f"/api/v1/approvals/tasks/{task_id}/approve",
            json={"version": version, "comment": "A"},
        ),
        rejection_world.manager.post(
            f"/api/v1/approvals/tasks/{task_id}/approve",
            json={"version": version, "comment": "B"},
        ),
    )
    assert sorted(response.status_code for response in responses) == [200, 409]
    after_gather = await _snapshot()

    late = await rejection_world.manager.post(
        f"/api/v1/approvals/tasks/{task_id}/approve",
        json={"version": version, "comment": "late"},
    )
    assert late.status_code == 409, late.text
    assert await _snapshot() == after_gather


async def test_concurrent_rejects_keep_one_side_effect(rejection_world) -> None:
    """两个客户端同时驳回同一任务，只有一个业务副作用。"""
    _, task_id, version = await _submit(rejection_world)
    responses = await asyncio.gather(
        rejection_world.manager.post(
            f"/api/v1/approvals/tasks/{task_id}/reject",
            json={"version": version, "comment": "A"},
        ),
        rejection_world.manager.post(
            f"/api/v1/approvals/tasks/{task_id}/reject",
            json={"version": version, "comment": "B"},
        ),
    )
    assert sorted(response.status_code for response in responses) == [200, 409]
    after_gather = await _snapshot()

    late = await rejection_world.manager.post(
        f"/api/v1/approvals/tasks/{task_id}/reject",
        json={"version": version, "comment": "late"},
    )
    assert late.status_code == 409, late.text
    assert await _snapshot() == after_gather
