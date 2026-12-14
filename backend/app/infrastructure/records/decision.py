"""提交时决策快照（阶段 2）。

决策记录与审批流、预算预留同事务写入；线上代码只提供 append 与 read，
不提供 update/delete 端口。重放只读取这里的 JSONB 快照。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.decision import POLICY_SNAPSHOT_SCHEMA_VERSION
from app.infrastructure.records.base import Base


class DecisionRecord(Base):
    """一笔申请提交时的决策快照。"""

    __tablename__ = "decision_records"
    __table_args__ = (
        # 当前审批流对一笔申请唯一，因此决策记录也唯一。重复提交由幂等层挡住。
        UniqueConstraint("request_id", name="uq_decision_request"),
        CheckConstraint("policy_version >= 1", name="ck_decision_policy_version"),
        CheckConstraint(
            "policy_snapshot_schema_version >= 1",
            name="ck_decision_snapshot_schema_version",
        ),
        CheckConstraint("engine_version <> ''", name="ck_decision_engine_version"),
        CheckConstraint(
            "jsonb_typeof(input_snapshot) = 'object'", name="ck_decision_input_object"
        ),
        CheckConstraint(
            "jsonb_typeof(policy_snapshot) = 'object'", name="ck_decision_policy_object"
        ),
        CheckConstraint(
            "jsonb_typeof(clause_snapshots) = 'array'",
            name="ck_decision_clauses_array",
        ),
        CheckConstraint(
            "jsonb_typeof(output_chain) = 'array'", name="ck_decision_output_array"
        ),
        Index("ix_decisions_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    request_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("purchase_requests.id", ondelete="CASCADE"), nullable=False
    )
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    engine_version: Mapped[str] = mapped_column(String(64), nullable=False)
    input_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    policy_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    policy_snapshot_schema_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=POLICY_SNAPSHOT_SCHEMA_VERSION
    )
    #: 按 `(clause_key, clause_version)` 保存当时命中的条款原件。
    clause_snapshots: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    output_chain: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
