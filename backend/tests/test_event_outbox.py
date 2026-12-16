"""plan3 阶段 4：事件 Outbox、投递去重与通知水位的持久化契约。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from app.application.coordinators.agent_tasks import AgentTaskRepository
from app.application.coordinators.settlement import build_settlement_coordinator
from app.database import SessionFactory
from app.domain.event_routing import route_deviation_event
from app.errors import BusinessError
from app.infrastructure.records.agent_task import AgentTaskEventRecord, AgentTaskRecord
from app.infrastructure.records.auth import UserRecord
from app.infrastructure.records.outbox import (
    EventDeliveryRecord,
    EventOutboxRecord,
)
from app.infrastructure.repositories.event_outbox_repo import EventOutboxRepository
from app.infrastructure.repositories.event_repo import RequestEventRepository
from app.infrastructure.repositories.policy_deviation_repo import SnapshotSaveResult
from app.infrastructure.runtime import approval_deviation_refresher
from app.main import app
from tests.conftest import login_as

pytestmark = pytest.mark.integration


@pytest.fixture
async def clean_event_outbox() -> AsyncIterator[list[uuid.UUID]]:
    """只清理本用例登记的 Outbox 事件；不触碰既有业务事件和通知。"""
    event_ids: list[uuid.UUID] = []
    yield event_ids
    async with SessionFactory() as session:
        outbox_ids = select(EventOutboxRecord.id).where(
            EventOutboxRecord.event_id.in_(event_ids)
        )
        await session.execute(
            delete(EventDeliveryRecord).where(
                EventDeliveryRecord.outbox_id.in_(outbox_ids)
            )
        )
        await session.execute(
            delete(EventOutboxRecord).where(
                EventOutboxRecord.event_id.in_(event_ids)
            )
        )
        task_ids = select(AgentTaskRecord.id).join(
            UserRecord, UserRecord.id == AgentTaskRecord.actor_id
        ).where(UserRecord.username.like("t-%"))
        await session.execute(
            delete(AgentTaskEventRecord).where(
                AgentTaskEventRecord.task_id.in_(task_ids)
            )
        )
        await session.execute(
            delete(AgentTaskRecord).where(AgentTaskRecord.id.in_(task_ids))
        )
        await session.commit()


async def test_request_event_routes_owner_once_and_replays_by_watermark(
    rejection_world,
    clean_event_outbox: list[uuid.UUID],
) -> None:
    create_response = await rejection_world.requester.post(
        "/api/v1/requests",
        json={
            "category_id": rejection_world.category_id,
            "title": "Outbox 审批事件",
            "reason": "阶段四验收",
            "urgency": "NORMAL",
        },
    )
    assert create_response.status_code == 201, create_response.text
    request_id = uuid.UUID(create_response.json()["id"])
    owner_id = rejection_world.requester_account.id

    async with SessionFactory() as session:
        event = await RequestEventRepository(session).append(
            request_id=request_id,
            event_type="APPROVAL_REJECTED",
            actor_id=owner_id,
            from_status="IN_APPROVAL",
            to_status="REJECTED",
            payload={"comment": "预算不够"},
        )
        clean_event_outbox.append(event.id)
        await session.commit()

        outbox = EventOutboxRepository(session)
        duplicate = await outbox.route_request(
            event_id=event.id,
            event_type="APPROVAL_REJECTED",
            source_event_seq=int(event.seq),
            thread_id=request_id,
            owner_id=owner_id,
            payload={"comment": "预算不够"},
            request_title="Outbox 审批事件",
            request_code="PR-TEST",
            actor_id=owner_id,
        )
        assert duplicate is False
        await session.commit()

        page = await outbox.list_notifications(
            recipient_id=owner_id, after_seq=0, limit=50
        )
        assert len(page["items"]) == 1
        item = page["items"][0]
        assert item["event_type"] == "APPROVAL_REJECTED"
        assert item["status"] == "NEEDS_ATTENTION"
        assert item["thread_id"] == str(request_id)
        assert item["title"] == "Outbox 审批事件 审批驳回"
        assert page["next_seq"] > 0

        replay = await outbox.list_notifications(
            recipient_id=owner_id,
            after_seq=page["next_seq"],
            limit=50,
        )
        assert replay["items"] == []

    other = await rejection_world.make_no_dept(["ADMIN"])
    other_client, _ = other
    page = await other_client.get("/api/v1/event-notifications?after_seq=0")
    assert page.status_code == 200, page.text
    assert page.json()["items"] == []


async def test_admin_deviation_event_is_filtered_and_watermarked(
    user_factory,
    clean_event_outbox: list[uuid.UUID],
) -> None:
    owner = await user_factory(roles=["REQUESTER"])
    admin = await user_factory(roles=["ADMIN"])
    route = route_deviation_event(
        {
            "metrics": {"alert_count": 1},
            "findings": [{"request_code": "PR-TEST", "level": "ALERT"}],
        },
        event_id=uuid.uuid4(),
        event_seq=21,
    )
    assert route is not None

    async with SessionFactory() as session:
        repo = EventOutboxRepository(session)
        inserted = await repo.route(
            route,
            event_id=uuid.uuid4(),
            source_event_seq=21,
            payload={"metrics": {"alert_count": 1}},
            owner_id=owner.id,
            actor_id=owner.id,
        )
        record = (
            await session.scalars(
                select(EventOutboxRecord).order_by(EventOutboxRecord.seq.desc())
            )
        ).first()
        assert inserted is True and record is not None
        clean_event_outbox.append(record.event_id)
        await session.commit()
        next_seq = (
            await repo.list_notifications(
                recipient_id=admin.id, after_seq=0, limit=50
            )
        )["next_seq"]

    owner_http = AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    )
    admin_http = AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    )
    await login_as(owner_http, owner)
    await login_as(admin_http, admin)
    owner_page = await owner_http.get("/api/v1/event-notifications?after_seq=0")
    admin_page = await admin_http.get("/api/v1/event-notifications?after_seq=0")
    admin_replay = await admin_http.get(
        f"/api/v1/event-notifications?after_seq={next_seq}"
    )
    assert owner_page.json()["items"] == []
    assert len(admin_page.json()["items"]) == 1
    assert admin_replay.json()["items"] == []
    await owner_http.aclose()
    await admin_http.aclose()


async def test_finished_task_writes_deduplicated_owner_delivery(
    user_factory,
    clean_event_outbox: list[uuid.UUID],
) -> None:
    account = await user_factory(roles=["REQUESTER"])
    async with SessionFactory() as session:
        repo = AgentTaskRepository(session)
        record = await repo.create(
            actor_id=account.id, title="任务完成通知", question="只读分析"
        )
        task_id = record.id
        await session.commit()

    async with SessionFactory() as session:
        repo = AgentTaskRepository(session)
        claimed = await repo.claim_next(worker_id="outbox-worker")
        assert claimed is not None and claimed.id == task_id
        version = int(claimed.version)
        await session.commit()

    async with SessionFactory() as session:
        repo = AgentTaskRepository(session)
        assert await repo.finish(
            task_id=task_id,
            expected_version=version,
            status="SUCCEEDED",
            result={"answer": "done"},
            worker_id="outbox-worker",
        )
        await session.commit()

    async with SessionFactory() as session:
        outbox = EventOutboxRepository(session)
        page = await outbox.list_notifications(
            recipient_id=account.id, after_seq=0, limit=50
        )
        assert len(page["items"]) == 1
        assert page["items"][0]["event_type"] == "TASK_SUCCEEDED"
        assert page["items"][0]["thread_id"] == str(task_id)
        assert page["items"][0]["title"] == "任务完成通知"
        clean_event_outbox.append(
            uuid.UUID(page["items"][0]["event_id"])
        )


async def test_projection_refresher_routes_only_actionable_deviation_updates(
    monkeypatch: pytest.MonkeyPatch,
    user_factory,
    clean_event_outbox: list[uuid.UUID],
) -> None:
    admin = await user_factory(roles=["ADMIN"])
    source_event_id = uuid.uuid4()
    analysis_payload = {
        "metrics": {"alert_count": 1},
        "findings": [{"request_code": "PR-TEST", "level": "ALERT"}],
    }
    snapshot_event_id = source_event_id

    class FakeSnapshot:
        source_event_id = snapshot_event_id
        source_event_seq = 31
        payload = analysis_payload

    class FakeCoordinator:
        def __init__(self, **_kwargs) -> None:
            pass

        async def refresh_snapshot(self, _event) -> SnapshotSaveResult:
            return SnapshotSaveResult(updated=True, record=FakeSnapshot())

    monkeypatch.setattr(
        "app.infrastructure.runtime.PolicyAuditCoordinator", FakeCoordinator
    )

    async with SessionFactory() as session:
        refresher = approval_deviation_refresher(session)
        result = await refresher(
            type(
                "_Event",
                (),
                {
                    "id": source_event_id,
                    "seq": 31,
                    "event_type": "APPROVAL_STARTED",
                },
            )()
        )
        assert result.updated is True
        record = (
            await session.scalars(
                select(EventOutboxRecord).order_by(EventOutboxRecord.seq.desc())
            )
        ).first()
        assert record is not None
        clean_event_outbox.append(record.event_id)
        await session.commit()
        page = await EventOutboxRepository(session).list_notifications(
            recipient_id=admin.id, after_seq=0, limit=50
        )

    assert len(page["items"]) == 1
    assert page["items"][0]["event_type"] == "POLICY_DEVIATION_UPDATED"
    assert page["items"][0]["title"] == "内控偏差需要人工确认"


async def test_payment_match_failure_leaves_owner_notification(
    rejection_world,
    clean_event_outbox: list[uuid.UUID],
) -> None:
    create_response = await rejection_world.requester.post(
        "/api/v1/requests",
        json={
            "category_id": rejection_world.category_id,
            "title": "匹配失败事件",
            "reason": "阶段四验收",
            "urgency": "NORMAL",
        },
    )
    assert create_response.status_code == 201, create_response.text
    request_id = uuid.UUID(create_response.json()["id"])
    owner_id = rejection_world.requester_account.id

    async with SessionFactory() as session:
        from app.infrastructure.records.purchase import PurchaseRequestRecord

        request = await session.get(PurchaseRequestRecord, request_id)
        assert request is not None
        request.status = "INVOICED"
        await session.commit()

    stub_request_id = request_id

    class StubPayment:
        id = uuid.uuid4()
        request_id = stub_request_id
        attempt_no = 1

    stub = StubPayment()

    async with SessionFactory() as session:
        coordinator = build_settlement_coordinator(
            session, claim_session_factory=SessionFactory
        )
        coordinator._payments = type(
            "_StubPayments",
            (),
            {"get": lambda *_args, **_kwargs: _return(stub)},
        )()
        with pytest.raises(BusinessError) as raised:
            await coordinator.pay_idempotent(
                payment_id=stub.id,
                actor_id=rejection_world.finance_account.id,
                roles=["FINANCE"],
                department_id=None,
                idempotency_key=uuid.uuid4().hex,
                expected_version=1,
            )
        assert raised.value.code == "MATCH_FAILED"

    async with SessionFactory() as session:
        from sqlalchemy import select as sa_select

        from app.infrastructure.records.purchase import RequestEventRecord

        event = (
            await session.scalars(
                sa_select(RequestEventRecord)
                .where(RequestEventRecord.request_id == request_id)
                .order_by(RequestEventRecord.seq.desc())
            )
        ).first()
        assert event is not None
        assert event.event_type == "INVOICE_MATCH_FAILED"
        clean_event_outbox.append(event.id)
        page = await EventOutboxRepository(session).list_notifications(
            recipient_id=owner_id, after_seq=0, limit=50
        )
        assert page["items"][-1]["event_type"] == "INVOICE_MATCH_FAILED"
        assert page["items"][-1]["status"] == "NEEDS_ATTENTION"


async def _return(value):
    return value
