"""白名单事件通知：只读当前用户的投递水位。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.boundaries.deps import CurrentUser, SessionDep
from app.infrastructure.repositories.event_outbox_repo import EventOutboxRepository

router = APIRouter(prefix="/api/v1/event-notifications", tags=["事件通知"])


class EventNotificationOut(BaseModel):
    notification_id: str
    event_id: uuid.UUID
    event_type: str
    thread_id: uuid.UUID
    title: str
    status: str
    payload: dict[str, Any]
    created_at: datetime


class EventNotificationListOut(BaseModel):
    items: list[EventNotificationOut]
    next_seq: int
    has_more: bool


@router.get("", response_model=EventNotificationListOut)
async def list_event_notifications(
    user: CurrentUser,
    session: SessionDep,
    after_seq: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> EventNotificationListOut:
    """只返回投递给自己的通知；水位由客户端持久化，重放不会重复展示。"""
    page = await EventOutboxRepository(session).list_notifications(
        recipient_id=user.id,
        after_seq=after_seq,
        limit=limit,
    )
    return EventNotificationListOut.model_validate(page)
