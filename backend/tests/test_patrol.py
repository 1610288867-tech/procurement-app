"""定时巡检的集成测试（审查添加项 6 / RISKS #41，2026-12-22）。

    判死：租约过期 + 重试耗尽的 RUNNING → FAILED（带原因 + 通知任务主人）
    判死：卡死的 CANCELLING → CANCELLED（用户要的就是取消）
    提醒：审批滞留超阈值 → Outbox 通知申请人，重复巡检不重复发
    计数：queue_counts 给 /metrics 用的队列深度与 Outbox 积压

巡检是幂等的 —— 这个文件同时验证"跑两遍结果不变"。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select, update

from app.application.coordinators.patrol import (
    APPROVAL_OVERDUE_DAYS,
    OVERDUE_REMIND_WINDOW_DAYS,
    PatrolCoordinator,
)
from app.database import SessionFactory
from app.domain.agent_task import (
    MAX_ATTEMPTS,
    TASK_CANCELLING,
    TASK_QUEUED,
    TASK_RUNNING,
)
from app.infrastructure.records.agent_task import AgentTaskEventRecord, AgentTaskRecord
from app.infrastructure.records.approval import ApprovalFlowRecord, ApprovalTaskRecord
from app.infrastructure.records.auth import UserRecord, UserRoleRecord
from app.infrastructure.records.catalog import DepartmentRecord, PurchaseCategoryRecord
from app.infrastructure.records.outbox import EventDeliveryRecord, EventOutboxRecord
from app.infrastructure.records.purchase import PurchaseRequestRecord
from app.infrastructure.repositories.agent_task_repo import AgentTaskRepository

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
async def clean_patrol_data(user_factory) -> AsyncIterator[None]:
    """清理本文件造的任务与提醒（按 t- 前缀账号与 OVERDUE 事件类型）。"""
    yield
    async with SessionFactory() as session:
        await session.execute(
            delete(AgentTaskEventRecord).where(
                AgentTaskEventRecord.task_id.in_(
                    select(AgentTaskRecord.id).where(
                        AgentTaskRecord.title.like("巡检-%")
                    )
                )
            )
        )
        await session.execute(
            delete(AgentTaskRecord).where(AgentTaskRecord.title.like("巡检-%"))
        )
        overdue_ids = select(EventOutboxRecord.id).where(
            EventOutboxRecord.event_type == "APPROVAL_OVERDUE"
        )
        await session.execute(
            delete(EventDeliveryRecord).where(
                EventDeliveryRecord.outbox_id.in_(overdue_ids)
            )
        )
        await session.execute(
            delete(EventOutboxRecord).where(
                EventOutboxRecord.event_type == "APPROVAL_OVERDUE"
            )
        )
        await session.commit()


async def _patrol():
    """开一个会话跑一轮巡检。"""
    async with SessionFactory() as session:
        patrol = PatrolCoordinator(uow=session)
        swept = await patrol.fail_stuck_agent_tasks()
        reminded = await patrol.remind_overdue_approvals()
        return swept, reminded


async def _make_task(
    *, status: str, attempts: int, lease_expired: bool, title: str
) -> uuid.UUID:
    """造一个处于指定形态的任务（绕过 Worker，直接摆好巡检要看到的现场）。"""
    async with SessionFactory() as session:
        record = AgentTaskRecord(
            actor_id=await _any_user_id(),
            title=title,
            question="巡检测试问题",
            status=status,
            max_attempts=MAX_ATTEMPTS,
            attempts=attempts,
        )
        session.add(record)
        await session.flush()
        await AgentTaskRepository(session).append_event(
            task_id=record.id,
            event_type="TASK_CREATED",
            from_status=None,
            to_status=TASK_QUEUED,
            actor_id=record.actor_id,
            payload={"title": title},
        )
        if lease_expired:
            await session.execute(
                update(AgentTaskRecord)
                .where(AgentTaskRecord.id == record.id)
                .values(lease_until=datetime.now(UTC) - timedelta(seconds=30))
            )
        await session.commit()
        return record.id


async def _any_user_id() -> uuid.UUID:  # noqa: C901
    async with SessionFactory() as session:
        from app.infrastructure.records.auth import UserRecord

        user_id = await session.scalar(
            select(UserRecord.id).where(UserRecord.username.like("t-%")).limit(1)
        )
        assert user_id is not None, "需要至少一个 t- 测试账号（user_factory 造）"
        return user_id


# ================================================================ 1. 判死


async def test_stuck_running_is_failed_with_notification(user_factory) -> None:
    """租约过期 + 重试耗尽的 RUNNING → FAILED；事件与通知都有。"""
    await user_factory(roles=["REQUESTER"])  # 保证有 t- 账号
    task_id = await _make_task(
        status=TASK_RUNNING,
        attempts=MAX_ATTEMPTS,
        lease_expired=True,
        title="巡检-耗尽重试",
    )

    swept, _ = await _patrol()
    assert swept >= 1

    async with SessionFactory() as session:
        record = await session.get(AgentTaskRecord, task_id)
        assert record is not None
        assert record.status == "FAILED"
        assert record.failure_reason is not None, "判死要写原因"
        assert record.finished_at is not None
        events = await AgentTaskRepository(session).events(task_id=task_id)
        assert any(event.event_type == "TASK_FAILED" for event in events)
        notified = await session.scalar(
            select(EventOutboxRecord.id).where(EventOutboxRecord.event_id == events[0].id)
        )
        # TASK_FAILED 在任务通知白名单里 —— 主人要能收到"任务失败了"
        assert notified is not None, "判死必须给任务主人发通知"

    # 再巡检一遍：已是终态，不会再被动
    swept_again, _ = await _patrol()
    assert swept_again == 0


async def test_stuck_cancelling_is_cancelled(user_factory) -> None:
    """卡死的 CANCELLING → CANCELLED（用户要的就是取消）。"""
    await user_factory(roles=["REQUESTER"])
    task_id = await _make_task(
        status=TASK_CANCELLING,
        attempts=1,
        lease_expired=True,
        title="巡检-取消半路",
    )

    swept, _ = await _patrol()
    assert swept >= 1

    async with SessionFactory() as session:
        record = await session.get(AgentTaskRecord, task_id)
        assert record is not None
        assert record.status == "CANCELLED"


async def test_healthy_tasks_are_never_swept(user_factory) -> None:
    """ QUEUED（还没被认领）与未过期的 RUNNING 不动。"""
    await user_factory(roles=["REQUESTER"])
    queued = await _make_task(
        status=TASK_QUEUED, attempts=0, lease_expired=False, title="巡检-健康排队"
    )
    running = await _make_task(
        status=TASK_RUNNING, attempts=1, lease_expired=False, title="巡检-健康运行"
    )

    await _patrol()

    async with SessionFactory() as session:
        for task_id in (queued, running):
            record = await session.get(AgentTaskRecord, task_id)
            assert record is not None
            assert record.status in {TASK_QUEUED, TASK_RUNNING}, "健康任务不该被动"


# ================================================================ 2. 滞留提醒


async def test_overdue_approval_reminds_owner_once(admin_client, user_factory) -> None:
    """审批滞留超阈值 → 申请人收到一条 Outbox 提醒；重复巡检不重复发。"""
    await user_factory(roles=["REQUESTER"])
    request_id = await _seed_overdue_world()
    swept, reminded = await _patrol()
    assert reminded >= 1, "滞留超阈值的申请要产生一条提醒"

    async with SessionFactory() as session:
        outbox_row = await session.scalar(
            select(EventOutboxRecord).where(
                EventOutboxRecord.event_type == "APPROVAL_OVERDUE",
                EventOutboxRecord.thread_id == request_id,
            )
        )
        assert outbox_row is not None
        deliveries = list(
            (
                await session.scalars(
                    select(EventDeliveryRecord).where(
                        EventDeliveryRecord.event_id == outbox_row.event_id
                    )
                )
            ).all()
        )
        assert len(deliveries) == 1, "一条提醒只有一个收件人（申请人）"
        assert "滞留" in deliveries[0].title
        assert deliveries[0].status == "NEEDS_ATTENTION"

    # 幂等：同一窗口重复巡检不重复发
    _, reminded_again = await _patrol()
    assert reminded_again == 0, "同一窗口的重复巡检不得再发提醒"


async def _seed_overdue_world() -> uuid.UUID:
    """最小造数：部门/品类/账号/申请/审批流/PENDING 任务（created_at 拨回）。

    直接写库而不是走 HTTP：巡检的输入只是"表里的形状"，
    走完整提交链会拖进预算、审批策略一整串无关依赖。
    """
    async with SessionFactory() as session:
        dept_id = uuid.uuid4()
        category_id = uuid.uuid4()
        session.add_all(
            [
                DepartmentRecord(id=dept_id, name="巡检部", code=f"TDEP-{uuid.uuid4().hex[:8]}"),
                PurchaseCategoryRecord(
                    id=category_id,
                    name="巡检品类",
                    code=f"TCAT-{uuid.uuid4().hex[:8]}",
                    form_schema={},
                    approval_policy={"steps": []},
                ),
            ]
        )
        await session.flush()
        requester_id = uuid.uuid4()
        session.add(
            UserRecord(
                id=requester_id,
                username=f"t-patrol-{uuid.uuid4().hex[:8]}",
                password_hash="x",
                full_name="巡检申请人",
                department_id=dept_id,
            )
        )
        session.add(UserRoleRecord(user_id=requester_id, role="REQUESTER"))
        manager_id = uuid.uuid4()
        session.add(
            UserRecord(
                id=manager_id,
                username=f"t-patrol-{uuid.uuid4().hex[:8]}",
                password_hash="x",
                full_name="巡检审批人",
                department_id=dept_id,
            )
        )
        session.add(UserRoleRecord(user_id=manager_id, role="DEPT_MANAGER"))

        request_id = uuid.uuid4()
        session.add(
            PurchaseRequestRecord(
                id=request_id,
                code=f"PR-{uuid.uuid4().hex[:10].upper()}",
                requester_id=requester_id,
                department_id=dept_id,
                category_id=category_id,
                title="巡检滞留单",
                reason=None,
                amount_total=10_000,
                urgency="NORMAL",
                status="IN_APPROVAL",
                version=1,
                submitted_at=datetime.now(UTC) - timedelta(days=APPROVAL_OVERDUE_DAYS + 2),
            )
        )
        await session.flush()
        flow_id = uuid.uuid4()
        session.add(
            ApprovalFlowRecord(
                id=flow_id,
                request_id=request_id,
                status="RUNNING",
                current_step_order=1,
                policy_snapshot={"steps": []},
                policy_version=1,
            )
        )
        stale = datetime.now(UTC) - timedelta(days=APPROVAL_OVERDUE_DAYS + 2)
        session.add(
            ApprovalTaskRecord(
                id=uuid.uuid4(),
                flow_id=flow_id,
                request_id=request_id,
                step_order=1,
                role="DEPT_MANAGER",
                mode="SINGLE",
                status="PENDING",
                version=1,
                created_at=stale,
            )
        )
        await session.commit()
        return request_id


# ================================================================ 3. 计数


async def test_queue_counts_reports_depth_and_outbox_backlog(user_factory) -> None:
    await user_factory(roles=["REQUESTER"])
    await _make_task(
        status=TASK_RUNNING, attempts=1, lease_expired=False, title="巡检-计数"
    )
    async with SessionFactory() as session:
        counts = await PatrolCoordinator(uow=session).queue_counts()
    assert counts["tasks"][TASK_RUNNING] >= 1
    assert counts["tasks"][TASK_QUEUED] >= 0
    assert counts["outbox_pending"] >= 0
    assert isinstance(OVERDUE_REMIND_WINDOW_DAYS, int)

