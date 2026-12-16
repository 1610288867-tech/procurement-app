"""业务 World 夹具共用的阶段四 Outbox 清理。"""

from __future__ import annotations

import uuid

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.records.outbox import EventDeliveryRecord, EventOutboxRecord


async def purge_event_outbox(
    session: AsyncSession,
    *,
    request_ids: list[uuid.UUID],
    actor_ids: list[uuid.UUID],
) -> None:
    """只清理测试请求线程和测试账号拥有的事件投递，不碰生产通知。"""
    outbox_ids = select(EventOutboxRecord.id).where(
        EventOutboxRecord.thread_id.in_(request_ids)
        | EventOutboxRecord.owner_id.in_(actor_ids)
    )
    await session.execute(
        delete(EventDeliveryRecord).where(
            EventDeliveryRecord.outbox_id.in_(outbox_ids)
            | EventDeliveryRecord.recipient_id.in_(actor_ids)
        )
    )
    await session.execute(
        delete(EventOutboxRecord).where(EventOutboxRecord.id.in_(outbox_ids))
    )
