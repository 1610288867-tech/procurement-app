"""偏差证据读模型的幂等 upsert。仓库只 flush，事务由协调者提交。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func as sa_func
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.records.policy_deviation import PolicyDeviationSnapshotRecord


@dataclass(frozen=True)
class SnapshotSaveResult:
    updated: bool
    record: PolicyDeviationSnapshotRecord


class PolicyDeviationSnapshotRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def _get(self, *, refresh_existing: bool = False) -> (
        PolicyDeviationSnapshotRecord | None
    ):
        statement = select(PolicyDeviationSnapshotRecord).where(
            PolicyDeviationSnapshotRecord.id == 1
        )
        if refresh_existing:
            statement = statement.execution_options(populate_existing=True)
        return (await self.session.scalars(statement)).first()

    async def get(self) -> PolicyDeviationSnapshotRecord | None:
        return await self._get()

    async def lock_for_refresh(self) -> None:
        """同一 Postgres 事务内串行化“读完整状态 → 保存投影”。"""

        await self.session.execute(
            select(sa_func.pg_advisory_xact_lock(862_241_775_046))
        )

    async def save(
        self,
        *,
        payload: dict[str, Any],
        event_id: uuid.UUID,
        event_seq: int,
        event_type: str,
    ) -> SnapshotSaveResult:
        statement = (
            insert(PolicyDeviationSnapshotRecord)
            .values(
                id=1,
                payload=payload,
                source_event_id=event_id,
                source_event_seq=event_seq,
                source_event_type=event_type,
            )
            .on_conflict_do_update(
                index_elements=[PolicyDeviationSnapshotRecord.id],
                set_={
                    "payload": payload,
                    "source_event_id": event_id,
                    "source_event_seq": event_seq,
                    "source_event_type": event_type,
                    "refreshed_at": func_now_for_upsert(),
                },
                where=(
                    (
                        PolicyDeviationSnapshotRecord.source_event_id
                        .is_distinct_from(event_id)
                    )
                    | (
                        PolicyDeviationSnapshotRecord.source_event_seq
                        .is_distinct_from(event_seq)
                    )
                    | (
                        PolicyDeviationSnapshotRecord.source_event_type
                        .is_distinct_from(event_type)
                    )
                ),
            )
            .returning(PolicyDeviationSnapshotRecord.source_event_seq)
        )
        updated_seq = (await self.session.execute(statement)).scalar_one_or_none()
        if updated_seq is None:
            existing = await self.get()
            if existing is None:  # pragma: no cover - 插入被并发取代时必有一行
                raise RuntimeError("偏差读模型投影失败：没有可读快照")
            return SnapshotSaveResult(updated=False, record=existing)
        record = await self._get(refresh_existing=True)
        if record is None:  # pragma: no cover - RETURNING 成功后必有一行
            raise RuntimeError("偏差读模型投影失败：更新后没有可读快照")
        return SnapshotSaveResult(updated=True, record=record)


def func_now_for_upsert() -> Any:
    """UPSERT SET 里使用的数据库时间。"""

    return sa_func.now()
