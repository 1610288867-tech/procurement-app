"""定时巡检（审查添加项 6 / RISKS #41，2026-12-22）。

Worker 每轮巡检与 `/metrics` 抓取共用的三个动作：

    fail_stuck_agent_tasks    卡死任务判死（终态 + 通知任务主人）
    remind_overdue_approvals  审批滞留提醒（Outbox 通知申请人）
    queue_counts              队列深度 / Outbox 积压（可观测三缺口之一）

事务边界在这一层（仓库只 flush）；巡检是**幂等**的：重复巡检不会重复判死
（行锁 + 条件更新），也不会重复提醒（event_id 用 uuid5 决定性派生，
Outbox 按 event_id 去重）—— 巡检跑多勤都不改变结果，只改变发现有多快。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select

from app.domain.agent_task import (
    TASK_CANCELLING,
    TASK_QUEUED,
    TASK_RUNNING,
    TASK_WAITING_INPUT,
)
from app.domain.enums import FLOW_RUNNING, TASK_PENDING
from app.domain.event_routing import route_overdue_reminder
from app.infrastructure.records.approval import ApprovalFlowRecord, ApprovalTaskRecord
from app.infrastructure.records.outbox import EventDeliveryRecord, EventOutboxRecord
from app.infrastructure.records.purchase import PurchaseRequestRecord
from app.infrastructure.repositories.agent_task_repo import AgentTaskRepository
from app.infrastructure.repositories.event_outbox_repo import EventOutboxRepository

#: 审批滞留多少天后提醒申请人。**写死不给开关**（与"至少三家"同一条口径：
#: 它是制度参数，不是部署差异）。第一版只提醒申请人 —— 未认领的任务没有
#: 单一收件人，投给"所有该级候选人"是扩面，另立项。
APPROVAL_OVERDUE_DAYS = 3

#: 提醒窗口（天）：同一张申请每 7 天最多提醒一次。
OVERDUE_REMIND_WINDOW_DAYS = 7

#: 幂等 COMPLETED 行保留期（天）。**写死不给开关**（2B.3 / #27，2026-12-22）：
#: 它就是幂等重放窗口 —— 响应体留存多久，客户端就能原样重放多久。
#: 30 天足够任何真实重试场景；更久的"重放"本来就该重新执行（业务守卫会拦）。
#: 全量口径见 `IdempotencyRepository.purge_completed`。
IDEMPOTENCY_COMPLETED_RETENTION_DAYS = 30

_KNOWN_TASK_STATUSES = (
    TASK_QUEUED,
    TASK_RUNNING,
    TASK_WAITING_INPUT,
    TASK_CANCELLING,
    "CANCELLED",
    "SUCCEEDED",
    "FAILED",
)


class PatrolCoordinator:
    def __init__(self, *, uow: Any) -> None:
        # uow 就是 AsyncSession（与其他协调者一致）；巡检自己提交，
        # 因为它不在任何业务请求的事务里。
        self._uow = uow

    async def fail_stuck_agent_tasks(self) -> int:
        """把"租约过期且重试耗尽"的 RUNNING / 卡死的 CANCELLING 判死（RISKS #41）。"""
        swept = await AgentTaskRepository(self._uow).fail_stuck_tasks()
        if swept:
            await self._uow.commit()
        return swept

    async def purge_idempotency_completed(self) -> int:
        """清掉超过保留期的幂等 COMPLETED 行（2B.3 / #27，2026-12-22）。

        挪进巡检的理由：原来只有 `purge_stale_in_progress`（挂每个写请求上），
        COMPLETED 行则**没人清**，表只增不减。放 Worker 巡检而不是写请求里，
        是清理的紧迫度（省几十 KB 磁盘）配不上拖慢每个写请求。
        保留期口径见 `IDEMPOTENCY_COMPLETED_RETENTION_DAYS`。
        """
        from app.infrastructure.repositories.idempotency_repo import IdempotencyRepository

        purged = await IdempotencyRepository(self._uow).purge_completed(
            older_than_days=IDEMPOTENCY_COMPLETED_RETENTION_DAYS
        )
        if purged:
            await self._uow.commit()
        return purged

    async def remind_overdue_approvals(self, *, now: datetime | None = None) -> int:
        """审批滞留提醒：PENDING 超阈值 → 给申请人发一条 Outbox 通知。

        查询口径：任务 `PENDING` 且**还在当前级**、所在流 `RUNNING`、
        创建时间早于阈值 —— 驳回/撤回/终止的单子不在提醒范围
        （它们的申请人在等的是别的东西）。每张申请每
        `OVERDUE_REMIND_WINDOW_DAYS` 天最多一条：event_id 由
        `uuid5(f"approval-overdue:{request_id}:{days // 窗口}")` 派生，
        Outbox 按 event_id 去重，巡检跑多少遍都只发一条。
        """
        current = now or datetime.now(UTC)
        threshold = current - timedelta(days=APPROVAL_OVERDUE_DAYS)
        rows = list(
            (
                await self._uow.scalars(
                    select(PurchaseRequestRecord)
                    .join(
                        ApprovalTaskRecord,
                        ApprovalTaskRecord.request_id == PurchaseRequestRecord.id,
                    )
                    .join(
                        ApprovalFlowRecord,
                        ApprovalFlowRecord.id == ApprovalTaskRecord.flow_id,
                    )
                    .where(
                        ApprovalTaskRecord.status == TASK_PENDING,
                        ApprovalTaskRecord.step_order
                        == ApprovalFlowRecord.current_step_order,
                        ApprovalFlowRecord.status == FLOW_RUNNING,
                        ApprovalTaskRecord.created_at < threshold,
                    )
                    .distinct()
                )
            ).all()
        )
        outbox = EventOutboxRepository(self._uow)
        sent = 0
        for request in rows:
            submitted = request.submitted_at or request.created_at
            if submitted.tzinfo is None:  # pragma: no cover - timestamptz 必带时区
                submitted = submitted.replace(tzinfo=UTC)
            days = max((current - submitted).days, 1)
            cycle = days // OVERDUE_REMIND_WINDOW_DAYS
            route = route_overdue_reminder(
                request_id=request.id,
                title=request.title,
                code=request.code,
                days=days,
            )
            delivered = await outbox.route(
                route,
                # 决定性 event_id：同一申请同一 7 天窗口只有一条，天然幂等
                event_id=uuid.uuid5(
                    uuid.NAMESPACE_URL, f"approval-overdue:{request.id}:{cycle}"
                ),
                source_event_seq=0,
                payload={"days": days, "code": request.code},
                owner_id=request.requester_id,
                actor_id=None,
            )
            if delivered:
                sent += 1
        if sent:
            await self._uow.commit()
        return sent

    async def queue_counts(self) -> dict[str, Any]:
        """队列深度（按状态）+ Outbox 未投递积压 —— /metrics 抓取时实时查。"""
        counts = await AgentTaskRepository(self._uow).queue_status_counts()
        tasks = {status: counts.get(status, 0) for status in _KNOWN_TASK_STATUSES}
        outbox_pending = int(
            (
                await self._uow.scalars(
                    select(func.count())
                    .select_from(EventOutboxRecord)
                    .where(
                        ~select(EventDeliveryRecord.id)
                        .where(EventDeliveryRecord.event_id == EventOutboxRecord.event_id)
                        .exists()
                    )
                )
            ).one()
        )
        return {"tasks": tasks, "outbox_pending": outbox_pending}
