"""事件 Outbox 与投递通知的数据访问；只追加，仓库只 flush。"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.event_routing import (
    AUDIENCE_ACTOR,
    AUDIENCE_ADMIN,
    AUDIENCE_FINANCE,
    AUDIENCE_OWNER,
    EventRoute,
    route_request_event,
    route_task_event,
)
from app.infrastructure.records.auth import UserRecord, UserRoleRecord
from app.infrastructure.records.outbox import (
    EventDeliveryRecord,
    EventOutboxRecord,
)


class EventOutboxRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def route_request(
        self,
        *,
        event_id: uuid.UUID,
        event_type: str,
        source_event_seq: int,
        thread_id: uuid.UUID,
        owner_id: uuid.UUID,
        payload: dict[str, Any],
        request_title: str,
        request_code: str,
        actor_id: uuid.UUID,
    ) -> bool:
        route = route_request_event(
            event_type,
            payload,
            thread_id=thread_id,
            owner_id=owner_id,
            request_title=request_title,
            request_code=request_code,
        )
        if route is None:
            return False
        return await self.route(
            route,
            event_id=event_id,
            source_event_seq=source_event_seq,
            payload=payload,
            owner_id=owner_id,
            actor_id=actor_id,
        )

    async def route_task(
        self,
        *,
        event_id: uuid.UUID,
        event_type: str,
        source_event_seq: int,
        task_id: uuid.UUID,
        actor_id: uuid.UUID,
        title: str,
        payload: dict[str, Any],
    ) -> bool:
        route = route_task_event(
            event_type,
            task_id=task_id,
            actor_id=actor_id,
            title=title,
        )
        if route is None:
            return False
        return await self.route(
            route,
            event_id=event_id,
            source_event_seq=source_event_seq,
            payload=payload,
            owner_id=actor_id,
            actor_id=actor_id,
        )

    async def route(
        self,
        route: EventRoute,
        *,
        event_id: uuid.UUID,
        source_event_seq: int,
        payload: dict[str, Any],
        owner_id: uuid.UUID | None,
        actor_id: uuid.UUID | None,
    ) -> bool:
        """按事件 ID 去重；重复投递不是业务错误，也不生成第二行通知。"""
        existing = await self.session.scalar(
            select(EventOutboxRecord.id).where(EventOutboxRecord.event_id == event_id)
        )
        if existing is not None:
            return False

        record = EventOutboxRecord(
            event_id=event_id,
            event_type=route.event_type,
            source_event_seq=max(0, source_event_seq),
            thread_id=route.thread_id,
            owner_id=owner_id,
            payload=payload,
        )
        self.session.add(record)
        await self.session.flush()

        recipients = await self._recipients(route, owner_id=owner_id, actor_id=actor_id)
        for recipient_id in recipients:
            self.session.add(
                EventDeliveryRecord(
                    outbox_id=record.id,
                    event_id=event_id,
                    event_type=route.event_type,
                    thread_id=route.thread_id,
                    recipient_id=recipient_id,
                    title=route.title,
                    status=route.status,
                    payload=payload,
                )
            )
        await self.session.flush()
        return True

    async def list_notifications(
        self, *, recipient_id: uuid.UUID, after_seq: int, limit: int
    ) -> dict[str, Any]:
        effective_limit = max(1, min(limit, 100))
        statement = (
            select(EventDeliveryRecord)
            .where(
                EventDeliveryRecord.recipient_id == recipient_id,
                EventDeliveryRecord.seq > max(0, after_seq),
            )
            .order_by(EventDeliveryRecord.seq, EventDeliveryRecord.id)
            .limit(effective_limit)
        )
        rows = list((await self.session.scalars(statement)).all())
        return {
            "items": [_delivery_payload(row) for row in rows],
            "next_seq": max(
                (int(row.seq) for row in rows), default=max(0, after_seq)
            ),
            "has_more": len(rows) == effective_limit,
        }

    async def _recipients(
        self,
        route: EventRoute,
        *,
        owner_id: uuid.UUID | None,
        actor_id: uuid.UUID | None,
    ) -> list[uuid.UUID]:
        if route.audience == AUDIENCE_OWNER:
            return [owner_id] if owner_id is not None else []
        if route.audience == AUDIENCE_ACTOR:
            return [actor_id] if actor_id is not None else []
        if route.audience == AUDIENCE_ADMIN:
            statement = (
                select(UserRecord.id)
                .join(UserRoleRecord, UserRoleRecord.user_id == UserRecord.id)
                .where(UserRoleRecord.role == "ADMIN", UserRecord.active.is_(True))
            )
            return list((await self.session.scalars(statement)).all())
        if route.audience == AUDIENCE_FINANCE:
            statement = (
                select(UserRecord.id)
                .join(UserRoleRecord, UserRoleRecord.user_id == UserRecord.id)
                .where(UserRoleRecord.role == "FINANCE", UserRecord.active.is_(True))
            )
            return list((await self.session.scalars(statement)).all())
        return []


def _delivery_payload(record: EventDeliveryRecord) -> dict[str, Any]:
    return {
        "notification_id": str(record.seq),
        "event_id": str(record.event_id),
        "event_type": record.event_type,
        "thread_id": str(record.thread_id),
        "title": record.title,
        "status": record.status,
        "payload": record.payload,
        "created_at": record.created_at.isoformat(),
    }


__all__ = ["EventOutboxRepository"]
