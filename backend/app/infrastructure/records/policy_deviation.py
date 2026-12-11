"""审批事件驱动的偏差证据读模型（阶段 5）。

这不是业务事实来源：`request_events`、审批任务、条款与决策记录仍是权威。
此表只保存最近一次确定性分析，便于工作台读取；重复或过期事件不会覆盖新快照。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Integer,
    String,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.records.base import Base


class PolicyDeviationSnapshotRecord(Base):
    """全局偏差证据卡的最新投影；`id=1` 是刻意的单行读模型。"""

    __tablename__ = "policy_deviation_snapshots"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_policy_projection_singleton"),
        CheckConstraint("source_event_seq >= 0", name="ck_policy_projection_seq"),
        CheckConstraint(
            "source_event_type <> ''", name="ck_policy_projection_event_type"
        ),
        CheckConstraint(
            "jsonb_typeof(payload) = 'object'", name="ck_policy_projection_payload"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    source_event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False
    )
    source_event_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    source_event_type: Mapped[str] = mapped_column(String(48), nullable=False)
    refreshed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
