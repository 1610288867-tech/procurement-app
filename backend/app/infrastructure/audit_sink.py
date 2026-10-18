"""被拒尝试的落库入口（M14）。

**它不是仓库方法，这点是刻意的。**

仓库层的纪律是"只 `flush()` 不 `commit()`"，事务边界在协调者手里；
但留痕必须在这里**自己开事务、自己提交**，原因只有一个：

    拒绝发生时，业务事务正在回滚。

跟着业务事务回滚的审计记录，等于"越权被拒那一刻什么都没留下"——
那正是 M14 要修的那个洞。所以这里三件事都跟仓库方法相反：
独立会话、显式 `commit()`、**吞掉异常**（见下）。

**为什么吞异常（fail-open）**：留痕失败不该把 403 变成 500。
用户看到的是"权限不足"，日志里留一条 warning 带 request_id ——
丢了哪条能查得到，比整段请求挂掉好。
"""

from __future__ import annotations

import logging
import uuid

from app.database import SessionFactory
from app.infrastructure.records.audit import DeniedAttemptRecord

logger = logging.getLogger("procurement")


async def record_denied_attempt(
    *,
    request_id: str | None,
    actor_id: uuid.UUID | None,
    actor_role: str | None,
    method: str,
    path: str,
    status_code: int,
    code: str,
    detail: str,
) -> None:
    """写一条拒绝留痕。失败只记日志，不向上抛。"""
    try:
        async with SessionFactory() as session:
            session.add(
                DeniedAttemptRecord(
                    request_id=request_id,
                    actor_id=actor_id,
                    actor_role=actor_role,
                    method=method,
                    path=path,
                    status_code=status_code,
                    code=code,
                    detail=detail,
                )
            )
            await session.commit()
    except Exception as exc:  # noqa: BLE001 - 留痕失败不能改变用户看到的 403
        logger.warning(
            "denied attempt not recorded request_id=%s path=%s error=%s",
            request_id,
            path,
            type(exc).__name__,
        )
