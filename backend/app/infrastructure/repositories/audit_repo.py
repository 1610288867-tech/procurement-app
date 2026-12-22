"""审计日志仓库（批次 A2）。

只做两件事：**追加**与**按条件读**。没有 update / delete —— 这不是遗漏，
是这张表的全部意义。写错一条，就再写一条修正；历史不能被抹掉。

`append` 只 `flush()`，不 `commit()`：它要跟业务动作在**同一个事务**里提交。
审计写不进去时，异常向上冒泡，业务事务一起回滚 —— 这样不会出现
"预算改了、审计没记"的窗口。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.records.audit import AuditLogRecord, DeniedAttemptRecord


class AuditLogRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def append(
        self,
        *,
        request_id: str | None,
        actor_id: Any,
        actor_role: str | None,
        action: str,
        target_type: str,
        target_id: str | None,
        before: Mapping[str, Any] | None,
        after: Mapping[str, Any] | None,
    ) -> AuditLogRecord:
        record = AuditLogRecord(
            request_id=request_id,
            actor_id=actor_id,
            actor_role=actor_role,
            action=action,
            target_type=target_type,
            target_id=target_id,
            before=dict(before) if before is not None else None,
            after=dict(after) if after is not None else None,
        )
        self.session.add(record)
        await self.session.flush()
        return record

    async def list_logs(
        self,
        *,
        action: str | None = None,
        actor_id: Any | None = None,
        target_type: str | None = None,
        target_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[Sequence[AuditLogRecord], int]:
        filters = []
        if action:
            filters.append(AuditLogRecord.action == action)
        if actor_id is not None:
            filters.append(AuditLogRecord.actor_id == actor_id)
        if target_type:
            filters.append(AuditLogRecord.target_type == target_type)
        if target_id:
            filters.append(AuditLogRecord.target_id == target_id)

        total = int(
            (
                await self.session.scalars(
                    select(func.count())
                    .select_from(AuditLogRecord)
                    .where(*filters)
                )
            ).one()
        )
        rows = (
            await self.session.scalars(
                select(AuditLogRecord)
                .where(*filters)
                .order_by(AuditLogRecord.occurred_at.desc(), AuditLogRecord.id.desc())
                .limit(max(1, min(limit, 200)))
                .offset(max(0, offset))
            )
        ).all()
        return list(rows), total

    async def list_denied(
        self,
        *,
        code: str | None = None,
        path_contains: str | None = None,
        actor_id: Any | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[Sequence[DeniedAttemptRecord], int]:
        """被拒留痕的只读分页（审查添加项 3，2026-12-22）。

        与 `list_logs` 同一条纪律：只读、只追加的表没有改/删入口；
        `path_contains` 用包含匹配（排障时往往只记得路径片段）。
        """
        filters = []
        if code:
            filters.append(DeniedAttemptRecord.code == code)
        if path_contains:
            filters.append(DeniedAttemptRecord.path.contains(path_contains))
        if actor_id is not None:
            filters.append(DeniedAttemptRecord.actor_id == actor_id)

        total = int(
            (
                await self.session.scalars(
                    select(func.count())
                    .select_from(DeniedAttemptRecord)
                    .where(*filters)
                )
            ).one()
        )
        rows = (
            await self.session.scalars(
                select(DeniedAttemptRecord)
                .where(*filters)
                .order_by(DeniedAttemptRecord.occurred_at.desc(), DeniedAttemptRecord.id.desc())
                .limit(max(1, min(limit, 200)))
                .offset(max(0, offset))
            )
        ).all()
        return list(rows), total
