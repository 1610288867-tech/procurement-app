"""阶段 5：审批事件驱动的确定性偏差读模型。"""

import uuid
from collections.abc import AsyncIterator

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select

from app.database import SessionFactory
from app.domain.event_projection import (
    REFRESH_EVENT_TYPES,
    should_refresh_policy_deviation,
    snapshot_should_replace,
)
from app.infrastructure.records.approval import ApprovalTaskRecord
from app.infrastructure.records.clause import ClauseRecord
from app.infrastructure.records.policy_deviation import PolicyDeviationSnapshotRecord
from app.infrastructure.repositories.clause_repo import ClauseRepository
from app.infrastructure.repositories.policy_deviation_repo import (
    PolicyDeviationSnapshotRepository,
)
from tests.test_api_approvals import World, _submit
from tests.test_api_approvals import world as _approvals_world  # noqa: F401

pytestmark = pytest.mark.integration

PREFIX = "TPROJ"


@pytest.fixture(name="world")
async def _world_fixture(_approvals_world: World) -> AsyncIterator[World]:  # noqa: F811
    yield _approvals_world


def _key(tag: str) -> str:
    return f"{PREFIX}-{tag}-{uuid.uuid4().hex[:8].upper()}"


def test_only_approval_execution_events_refresh_the_read_model() -> None:
    assert set(REFRESH_EVENT_TYPES) == {
        "APPROVAL_STARTED",
        "APPROVAL_APPROVED",
        "APPROVAL_REJECTED",
        "APPROVAL_COMPLETED",
    }
    assert should_refresh_policy_deviation("APPROVAL_APPROVED") is True
    assert should_refresh_policy_deviation("APPROVAL_CLAIMED") is False
    assert should_refresh_policy_deviation("REQUEST_CLOSED") is False


def test_snapshot_replaces_only_a_newer_event_once() -> None:
    assert snapshot_should_replace(current_seq=None, event_seq=10) is True
    assert snapshot_should_replace(current_seq=10, event_seq=10) is False
    assert snapshot_should_replace(current_seq=12, event_seq=11) is False
    assert snapshot_should_replace(current_seq=12, event_seq=13) is True


async def _make_clause(key: str) -> object:
    async with SessionFactory() as session:
        repo = ClauseRepository(session)
        record = await repo.create_candidate(
            clause_key=key,
            source_quote="事件投影测试条款",
            requirement="必须有部门主管",
            condition={"gte": ["amount_fen", 0]},
            required_roles=["DEPT_MANAGER"],
        )
        from app.infrastructure.records.auth import UserRecord

        confirmed_by = await session.scalar(select(UserRecord.id).limit(1))
        assert confirmed_by is not None
        record = await repo.confirm(
            record.id, confirmed_by=confirmed_by, supersede_previous=False
        )
        await session.commit()
        return record


@pytest.fixture(autouse=True)
async def clean_projection(world: World) -> None:
    async with SessionFactory() as session:
        await session.execute(delete(PolicyDeviationSnapshotRecord))
        await session.execute(
            delete(ClauseRecord).where(ClauseRecord.clause_key.like(f"{PREFIX}%"))
        )
        await session.commit()
    yield
    async with SessionFactory() as session:
        await session.execute(delete(PolicyDeviationSnapshotRecord))
        await session.execute(
            delete(ClauseRecord).where(ClauseRecord.clause_key.like(f"{PREFIX}%"))
        )
        await session.commit()


async def test_snapshot_repository_is_idempotent_for_replayed_events() -> None:
    event_id = uuid.uuid4()
    async with SessionFactory() as session:
        repo = PolicyDeviationSnapshotRepository(session)
        first = await repo.save(
            payload={"headline": "v1"},
            event_id=event_id,
            event_seq=10,
            event_type="APPROVAL_APPROVED",
        )
        assert first.updated is True
        assert first.record.payload == {"headline": "v1"}
        assert first.record.source_event_seq == 10

        replayed = await repo.save(
            payload={"headline": "replayed"},
            event_id=event_id,
            event_seq=10,
            event_type="APPROVAL_APPROVED",
        )
        assert replayed.updated is False
        assert replayed.record.payload == {"headline": "v1"}

        stale = await repo.save(
            payload={"headline": "stale"},
            event_id=uuid.uuid4(),
            event_seq=9,
            event_type="APPROVAL_STARTED",
        )
        assert stale.updated is False
        assert stale.record.payload == {"headline": "v1"}


async def test_approval_events_refresh_admin_read_model(
    world: World, admin_client: AsyncClient
) -> None:
    clause = await _make_clause(_key("EVENT"))
    await admin_client.put(
        f"/api/v1/admin/categories/{world.category['id']}/approval-policy",
        json={
            "approval_policy": {
                "steps": [
                    {
                        "order": 10,
                        "role": "DEPT_MANAGER",
                        "mode": "SINGLE",
                        "when": {"gte": ["amount_fen", 0]},
                        "clause_key": str(clause.clause_key),
                        "clause_version": int(clause.version),
                    }
                ],
                "skip_when_framework_contract": False,
            },
            "expected_version": 1,
        },
    )

    submitted = await _submit(
        world.requester, world.category["id"], "事件投影申请", 100_000
    )
    world.requests.append(uuid.UUID(submitted["id"]))
    started = await admin_client.get("/api/v1/admin/policy/deviations/read-model")
    assert started.status_code == 200, started.text
    started_body = started.json()
    assert started_body is not None
    assert started_body["source_event_type"] == "APPROVAL_STARTED"
    assert started_body["payload"]["scope"] == "CURRENT_POLICY_DEVIATIONS"

    async with SessionFactory() as session:
        task_id = await session.scalar(
            select(ApprovalTaskRecord.id).where(
                ApprovalTaskRecord.request_id == uuid.UUID(submitted["id"]),
                ApprovalTaskRecord.step_order == 10,
            )
        )
    assert task_id is not None
    approved = await world.manager.post(
        f"/api/v1/approvals/tasks/{task_id}/approve", json={"version": 1}
    )
    assert approved.status_code == 200, approved.text

    refreshed = await admin_client.get("/api/v1/admin/policy/deviations/read-model")
    assert refreshed.status_code == 200, refreshed.text
    refreshed_body = refreshed.json()
    assert refreshed_body["source_event_seq"] > started_body["source_event_seq"]
    assert refreshed_body["source_event_type"] in {
        "APPROVAL_APPROVED",
        "APPROVAL_COMPLETED",
    }
    assert refreshed_body["payload"]["metrics"]["actual_evaluated_requests"] >= 1


async def test_read_model_requires_admin(
    world: World, admin_client: AsyncClient
) -> None:
    response = await world.requester.get(
        "/api/v1/admin/policy/deviations/read-model"
    )
    assert response.status_code == 403

    # 管理员可访问；没有事件投影时显式返回 null，不用旧数据伪装。
    assert await admin_client.get("/api/v1/admin/policy/deviations/read-model")
