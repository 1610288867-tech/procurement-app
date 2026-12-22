"""管理动作审计（批次 A2）。

`AuditTrail` 与 `AuditCoordinator` 是同一份数据的两个方向：

    AuditTrail        写：由管理员接口装配，交给主数据/账号协调者，在 commit 前落一行
    AuditCoordinator  读：管理员审计页用，只读、带筛选与分页

**为什么写在协调者里而不是接口里**：`AuditTrail.record()` 只 flush，不 commit。
主数据协调者原本就在方法末尾 commit；把审计放在那之前，才能做到
"预算改了，审计一定也写了"——若审计写失败，整个事务回滚。
放在接口层"先执行业务、再补审计"会留下一个成功但无审计的窗口。

本模块不 import 任何框架；存储细节由 `AuditLogRepositoryPort` 提供。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from app.application.ports import AuditLogRepositoryPort, AuditLogView, DeniedAttemptView


class AuditTrail:
    """一次管理员请求的审计写入口。由调用方提供 actor / request_id。"""

    def __init__(
        self,
        *,
        logs: AuditLogRepositoryPort,
        actor_id: uuid.UUID | None,
        actor_role: str | None,
        request_id: str | None,
    ) -> None:
        self._logs = logs
        self._actor_id = actor_id
        self._actor_role = actor_role
        self._request_id = request_id

    async def record(
        self,
        *,
        action: str,
        target_type: str,
        target_id: str | None,
        before: Mapping[str, Any] | None,
        after: Mapping[str, Any] | None,
    ) -> None:
        await self._logs.append(
            request_id=self._request_id,
            actor_id=self._actor_id,
            actor_role=self._actor_role,
            action=action,
            target_type=target_type,
            target_id=target_id,
            before=before,
            after=after,
        )


class AuditCoordinator:
    """审计日志的只读视图。"""

    def __init__(self, *, logs: AuditLogRepositoryPort) -> None:
        self._logs = logs

    async def list_logs(
        self,
        *,
        action: str | None = None,
        actor_id: uuid.UUID | None = None,
        target_type: str | None = None,
        target_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[Sequence[AuditLogView], int]:
        return await self._logs.list_logs(
            action=action,
            actor_id=actor_id,
            target_type=target_type,
            target_id=target_id,
            limit=max(1, min(limit, 200)),
            offset=max(0, offset),
        )

    async def list_denied(
        self,
        *,
        code: str | None = None,
        path_contains: str | None = None,
        actor_id: uuid.UUID | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[Sequence[DeniedAttemptView], int]:
        """被拒留痕的只读视图（审查添加项 3，2026-12-22）。

        M14 写入端早已存在（每个 403 一条），缺的是读的入口 ——
        "授权失败留痕"只有写没有看，等于记了账没人对账，
        误触发的拒绝（批次 A 撞到过三处）要靠翻库才能发现。
        """
        return await self._logs.list_denied(
            code=code,
            path_contains=path_contains,
            actor_id=actor_id,
            limit=max(1, min(limit, 200)),
            offset=max(0, offset),
        )
