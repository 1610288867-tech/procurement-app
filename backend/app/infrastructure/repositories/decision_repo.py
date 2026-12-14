"""决策记录仓库（阶段 2）。

只有 append/get。这里刻意不提供 update/delete：重放和展示都只读快照。
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.decision import POLICY_SNAPSHOT_SCHEMA_VERSION
from app.infrastructure.records.decision import DecisionRecord


class DecisionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        *,
        request_id: uuid.UUID,
        policy_version: int,
        engine_version: str,
        input_snapshot: dict,
        policy_snapshot: dict,
        policy_snapshot_schema_version: int = POLICY_SNAPSHOT_SCHEMA_VERSION,
        clause_snapshots: list[dict],
        output_chain: list[dict],
    ) -> DecisionRecord:
        record = DecisionRecord(
            request_id=request_id,
            policy_version=policy_version,
            engine_version=engine_version,
            input_snapshot=dict(input_snapshot),
            policy_snapshot=dict(policy_snapshot),
            policy_snapshot_schema_version=policy_snapshot_schema_version,
            clause_snapshots=list(clause_snapshots),
            output_chain=list(output_chain),
        )
        self.session.add(record)
        await self.session.flush()
        return record

    async def get_by_request(self, request_id: uuid.UUID) -> DecisionRecord | None:
        statement = select(DecisionRecord).where(DecisionRecord.request_id == request_id)
        return (await self.session.scalars(statement)).one_or_none()
