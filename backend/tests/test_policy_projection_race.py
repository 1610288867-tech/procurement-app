"""阶段 5 并发投影返修：事件分配序号不等于提交顺序。"""

import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import select

from app.database import SessionFactory
from app.infrastructure.records.policy_deviation import PolicyDeviationSnapshotRecord
from app.infrastructure.records.purchase import RequestEventRecord
from app.infrastructure.repositories.event_repo import RequestEventRepository
from app.infrastructure.repositories.policy_deviation_repo import (
    PolicyDeviationSnapshotRepository,
)
from tests.test_api_approvals import World, _submit
from tests.test_api_approvals import world as _approvals_world  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture(name="world")
async def _world_fixture(_approvals_world: World) -> AsyncIterator[World]:  # noqa: F811
    yield _approvals_world


async def test_lower_committed_event_can_rebuild_a_complete_snapshot(
    world: World,
) -> None:
    """高 seq 先提交时，后提交的低 seq 事件刷新必须能补全投影。"""

    submitted = await _submit(
        world.requester, world.category["id"], "投影并发样例", 50_000
    )
    request_id = uuid.UUID(submitted["id"])
    world.requests.append(request_id)

    async with SessionFactory() as session:
        event = await RequestEventRepository(session).append(
            request_id=request_id,
            event_type="APPROVAL_APPROVED",
            actor_id=world.requester_account.id,
            payload={"phase": "late-low"},
        )
        low_seq = int(event.seq)
        low_repo = PolicyDeviationSnapshotRepository(session)

        async with SessionFactory() as high_session:
            high_repo = PolicyDeviationSnapshotRepository(high_session)
            await high_repo.save(
                payload={"phase": "high-only", "missing_low_event": True},
                event_id=uuid.uuid4(),
                event_seq=low_seq + 1,
                event_type="APPROVAL_COMPLETED",
            )
            await high_session.commit()

        await low_repo.save(
            payload={"phase": "complete", "includes_low_event": True},
            event_id=event.id,
            event_seq=low_seq,
            event_type="APPROVAL_APPROVED",
        )
        await session.commit()

    async with SessionFactory() as session:
        snapshot = (
            await session.scalars(
                select(PolicyDeviationSnapshotRecord).where(
                    PolicyDeviationSnapshotRecord.id == 1
                )
            )
        ).one()
        event_count = len(
            (
                await session.scalars(
                    select(RequestEventRecord.id).where(
                        RequestEventRecord.request_id == request_id
                    )
                )
            ).all()
        )

    assert snapshot.payload["phase"] == "complete"
    assert snapshot.source_event_seq == low_seq
    assert event_count >= 1  # 低序号业务事件最终已提交
