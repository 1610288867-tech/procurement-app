"""撤回关闭审批流的条件更新失败必须有明确冲突语义。"""

from __future__ import annotations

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
)


async def _submit(world) -> tuple[str, int]:
    created = await world.requester.post(
        "/api/v1/requests",
        json={"category_id": world.category_id, "title": "撤回流竞态用例"},
    )
    assert created.status_code == 201, created.text
    request_id, version = created.json()["id"], created.json()["version"]
    items = await world.requester.put(
        f"/api/v1/requests/{request_id}/items",
        json={
            "version": version,
            "items": [
                {
                    "name": "撤回流竞态物料",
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
        headers={"Idempotency-Key": str(uuid.uuid4())},
        json={"version": items.json()["version"]},
    )
    assert submitted.status_code == 200, submitted.text
    return request_id, submitted.json()["version"]


async def _withdraw(
    world,
    request_id: str,
    version: int,
    *,
    idempotency_key: str | None = None,
):
    return await world.requester.post(
        f"/api/v1/requests/{request_id}/withdraw",
        headers={"Idempotency-Key": idempotency_key or str(uuid.uuid4())},
        json={"version": version},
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


async def test_withdraw_rolls_back_when_complete_flow_condition_fails(
    rejection_world,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """条件更新失败等价于并发关闭；撤回不能带着新状态继续释放预算。"""
    request_id, version = await _submit(rejection_world)
    before = await _snapshot()
    key = str(uuid.uuid4())

    async def complete_flow_returns_false(*args: object, **kwargs: object) -> bool:
        return False

    with monkeypatch.context() as patched:
        patched.setattr(
            ApprovalRepository,
            "complete_flow",
            complete_flow_returns_false,
        )
        response = await _withdraw(
            rejection_world, request_id, version, idempotency_key=key
        )

    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "CONFLICT"
    assert await _snapshot() == before

    retried = await _withdraw(
        rejection_world, request_id, version, idempotency_key=key
    )
    assert retried.status_code == 200, retried.text
    assert retried.json()["status"] == "WITHDRAWN"
    after_retry = await _snapshot()

    replayed = await _withdraw(
        rejection_world, request_id, version, idempotency_key=key
    )
    assert replayed.status_code == 200, replayed.text
    assert replayed.json() == retried.json()
    assert await _snapshot() == after_retry
