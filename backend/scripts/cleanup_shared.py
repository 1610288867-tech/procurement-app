"""共享的清理构件：按外键顺序删除「申请关联」与「账号关联」的行。

`testdata_cleanup.py`（测试前缀）与 `seed_demo.py --purge`（DEMO 前缀）共用
同一份删除顺序 —— 各写一遍必然漂移：谁先新增一张 RESTRICT 表，另一个清理器
就在删申请/删账号那一步撞外键，而报错指向 users / purchase_requests，
与"我在清数据"看起来毫无关系（2026-12-22 审查 P1-8：演示数据走真实 HTTP
会产生通知，`event_outbox.owner_id` / `event_deliveries.recipient_id`
对 users 是 RESTRICT，旧 purge 没删它们 → 演示单走完付款流程后 --purge 必炸）。

============================ 顺序的唯一依据是外键 ============================

RESTRICT（不先显式删就挡住后面的删除）：
    event_deliveries.recipient_id → users
    event_outbox.owner_id         → users
    agent_runs.actor_id           → users
    agent_tasks.actor_id          → users
    chat_sessions.user_id         → users
    chat_feedback.user_id         → users
    budget_transactions.budget_id → budgets

CASCADE（可隐式删，但显式删一次让"清了多少"可核对）：
    event_deliveries.outbox_id → event_outbox（先删投递再删 Outbox）
    agent_task_events.task_id  → agent_tasks
    chat_messages.session_id   → chat_sessions
    明细/事件/报价/附件/审批/订单/发票/付款/预算流水 → purchase_requests

两个入口都**只删调用方选定的 id 集合**：判据（前缀）留给调用方，
本模块不认识任何前缀 —— 误删防线在调用方的选择查询里。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.records.agent_run import AgentRunRecord
from app.infrastructure.records.agent_task import (
    AgentTaskEventRecord,
    AgentTaskRecord,
)
from app.infrastructure.records.approval import (
    ApprovalFlowRecord,
    ApprovalTaskRecord,
)
from app.infrastructure.records.attachment import AttachmentRecord
from app.infrastructure.records.auth import UserRecord, UserRoleRecord
from app.infrastructure.records.knowledge import (
    ChatMessageRecord,
    ChatSessionRecord,
)
from app.infrastructure.records.outbox import EventDeliveryRecord, EventOutboxRecord
from app.infrastructure.records.purchase import (
    IdempotencyRecord,
    PurchaseItemRecord,
    PurchaseRequestRecord,
    RequestEventRecord,
)
from app.infrastructure.records.sourcing import QuotationRecord


async def delete_request_scoped_rows(
    session: AsyncSession, *, request_ids: Sequence[uuid.UUID]
) -> dict[str, int]:
    """删一批申请的**从属行**（不含申请主行本身，主行由调用方删并计数）。

    幂等记录按 scope LIKE 删（scope 形如 `POST:/api/v1/requests/{id}/submit`，
    没有独立列可认）；通知按 `thread_id` 认 —— Outbox/投递的 thread 就是申请 id，
    **先删投递、再删 Outbox**（投递的 outbox_id 虽是 CASCADE，显式删可核对）。
    其余从属表显式删一次只为拿到条数；真正的完整性由外键兜底。
    """
    counts: dict[str, int] = {}
    for request_id in request_ids:
        counts.setdefault("幂等记录(scope)", 0)
        counts["幂等记录(scope)"] += (
            await session.execute(
                delete(IdempotencyRecord).where(
                    IdempotencyRecord.scope.like(f"%{request_id}%")
                )
            )
        ).rowcount or 0

    ids = list(request_ids)
    counts["事件投递(thread)"] = (
        await session.execute(
            delete(EventDeliveryRecord).where(EventDeliveryRecord.thread_id.in_(ids))
        )
    ).rowcount or 0
    counts["事件 Outbox(thread)"] = (
        await session.execute(
            delete(EventOutboxRecord).where(EventOutboxRecord.thread_id.in_(ids))
        )
    ).rowcount or 0
    for label, model in (
        ("审批任务", ApprovalTaskRecord),
        ("审批流", ApprovalFlowRecord),
        ("事件", RequestEventRecord),
        ("报价", QuotationRecord),
        ("附件", AttachmentRecord),
        ("明细", PurchaseItemRecord),
    ):
        counts[label] = (
            await session.execute(delete(model).where(model.request_id.in_(ids)))
        ).rowcount or 0
    return counts


async def delete_request_rows(
    session: AsyncSession, *, request_ids: Sequence[uuid.UUID]
) -> int:
    """删申请主行（从属行先经 `delete_request_scoped_rows` 清掉）。"""
    if not request_ids:
        return 0
    return (
        await session.execute(
            delete(PurchaseRequestRecord).where(PurchaseRequestRecord.id.in_(request_ids))
        )
    ).rowcount or 0


async def delete_user_scoped_rows(
    session: AsyncSession, *, user_ids: Sequence[uuid.UUID]
) -> dict[str, int]:
    """删一批账号的**引用行与账号本身**（含角色行）。

    顺序即文件头的外键清单：先删"指向账号"的 RESTRICT 行
    （Agent 任务/运行、聊天、通知的收件人与拥有者），最后删角色与账号。
    通知删两个口径：**收件人是他**（recipient_id）与 **Outbox 是他发的**
    （owner_id，投递随 CASCADE 但先按 Outbox 显式删一轮可核对）——
    只删收件人口径会留下"他发的通知"挡住删账号。
    """
    counts: dict[str, int] = {}
    ids = list(user_ids)
    counts["幂等记录"] = (
        await session.execute(
            delete(IdempotencyRecord).where(IdempotencyRecord.actor_id.in_(ids))
        )
    ).rowcount or 0
    counts["事件(actor)"] = (
        await session.execute(
            delete(RequestEventRecord).where(RequestEventRecord.actor_id.in_(ids))
        )
    ).rowcount or 0
    counts["审批任务(参与)"] = (
        await session.execute(
            delete(ApprovalTaskRecord).where(
                ApprovalTaskRecord.decided_by.in_(ids)
                | ApprovalTaskRecord.assignee_id.in_(ids)
            )
        )
    ).rowcount or 0
    counts["Agent 任务事件"] = (
        await session.execute(
            delete(AgentTaskEventRecord).where(
                AgentTaskEventRecord.task_id.in_(
                    select(AgentTaskRecord.id).where(
                        AgentTaskRecord.actor_id.in_(ids)
                    )
                )
            )
        )
    ).rowcount or 0
    counts["Agent 任务"] = (
        await session.execute(
            delete(AgentTaskRecord).where(AgentTaskRecord.actor_id.in_(ids))
        )
    ).rowcount or 0
    counts["Agent 运行"] = (
        await session.execute(
            delete(AgentRunRecord).where(AgentRunRecord.actor_id.in_(ids))
        )
    ).rowcount or 0
    doomed_sessions = select(ChatSessionRecord.id).where(
        ChatSessionRecord.user_id.in_(ids)
    )
    counts["聊天消息"] = (
        await session.execute(
            delete(ChatMessageRecord).where(
                ChatMessageRecord.session_id.in_(doomed_sessions)
            )
        )
    ).rowcount or 0
    counts["会话"] = (
        await session.execute(
            delete(ChatSessionRecord).where(ChatSessionRecord.user_id.in_(ids))
        )
    ).rowcount or 0
    counts["事件投递(收件人)"] = (
        await session.execute(
            delete(EventDeliveryRecord).where(
                EventDeliveryRecord.recipient_id.in_(ids)
            )
        )
    ).rowcount or 0
    counts["事件投递(Outbox)"] = (
        await session.execute(
            delete(EventDeliveryRecord).where(
                EventDeliveryRecord.outbox_id.in_(
                    select(EventOutboxRecord.id).where(
                        EventOutboxRecord.owner_id.in_(ids)
                    )
                )
            )
        )
    ).rowcount or 0
    counts["事件 Outbox"] = (
        await session.execute(
            delete(EventOutboxRecord).where(EventOutboxRecord.owner_id.in_(ids))
        )
    ).rowcount or 0
    counts["用户角色"] = (
        await session.execute(
            delete(UserRoleRecord).where(UserRoleRecord.user_id.in_(ids))
        )
    ).rowcount or 0
    counts["账号"] = (
        await session.execute(
            delete(UserRecord).where(UserRecord.id.in_(ids))
        )
    ).rowcount or 0
    return counts
