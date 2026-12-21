"""独立 Agent 任务 Worker：只接只读问答任务，进程退出由 Ctrl+C 控制。"""

from __future__ import annotations

import asyncio
import sys
import time
import uuid
from contextlib import suppress

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        with suppress(OSError, ValueError):
            _stream.reconfigure(encoding="utf-8", errors="replace")

from pathlib import Path  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # noqa: E402

from app.application.coordinators.agent_tasks import (  # noqa: E402
    AgentTaskRunner,
    AgentTaskSnapshot,
)
from app.application.coordinators.auth import Principal  # noqa: E402
from app.application.knowledge_quota import (  # noqa: E402
    charge_chat_quota,
    ensure_chat_quota,
)
from app.boundaries.http.knowledge import knowledge_coordinator  # noqa: E402
from app.database import SessionFactory  # noqa: E402
from app.infrastructure.records.agent_run import AgentRunRecord  # noqa: E402
from app.infrastructure.repositories.agent_run_repo import AgentRunRepository  # noqa: E402
from app.infrastructure.token_quota import token_quota  # noqa: E402

WORKER_ID = f"agent-task-worker-{uuid.uuid4().hex[:8]}"


async def _roles_for(actor_id: uuid.UUID) -> tuple[list[str], uuid.UUID | None]:
    from sqlalchemy import select

    from app.infrastructure.records.auth import UserRecord, UserRoleRecord

    async with SessionFactory() as session:
        user = await session.get(UserRecord, actor_id)
        if user is None:
            raise RuntimeError("任务账号不存在")
        # 与登录/令牌校验同一口径（auth.login / decode_token）：停用账号不能
        # 借在途或排队任务继续以其角色读数据。
        if not user.active:
            raise RuntimeError("任务账号已停用，任务终止")
        roles = list(
            (
                await session.scalars(
                    select(UserRoleRecord.role).where(
                        UserRoleRecord.user_id == actor_id
                    )
                )
            ).all()
        )
        return roles, user.department_id


async def _latest_agent_run(snapshot: AgentTaskSnapshot) -> AgentRunRecord | None:
    if snapshot.attempt <= 1:
        return None
    from sqlalchemy import select

    async with SessionFactory() as session:
        conditions = [
            AgentRunRecord.actor_id == snapshot.actor_id,
            AgentRunRecord.question == snapshot.question,
        ]
        if snapshot.created_at is not None:
            conditions.append(AgentRunRecord.created_at >= snapshot.created_at)
        statement = (
            select(AgentRunRecord)
            .where(*conditions)
            .order_by(AgentRunRecord.created_at.desc(), AgentRunRecord.id.desc())
            .limit(1)
        )
        return await session.scalar(statement)


async def answer(snapshot: AgentTaskSnapshot) -> dict[str, object]:
    roles, department_id = await _roles_for(snapshot.actor_id)
    principal = Principal(
        id=snapshot.actor_id,
        username=f"agent-task-{snapshot.id}",
        full_name="Agent 任务",
        department_id=department_id,
        roles=tuple(roles),
    )
    previous = await _latest_agent_run(snapshot)
    if previous is not None and previous.status == "RUNNING":
        async with SessionFactory() as session:
            interrupted = await AgentRunRepository(session).mark_interrupted(
                run_id=previous.id,
                reason="Agent 任务租约已恢复，旧执行显式中断",
                expected_version=previous.version,
            )
            if not interrupted:
                raise RuntimeError("旧 Agent 运行已被其他 Worker 接续")
            await session.commit()
    if previous is not None and previous.status == "FINISHED" and previous.answer is not None:
        return {
            "answer": previous.answer,
            "session_id": str(previous.session_id),
            "agent_run_id": str(previous.id),
            "agent_reused_steps": sum(
                1 for item in (previous.trace or []) if item.get("kind") == "tool_call"
            ),
            "recovered_without_reexecution": True,
        }
    async with SessionFactory() as session:
        coordinator = knowledge_coordinator(session)
        # 与 HTTP 边界共用同一份配额闸门（application/knowledge_quota.py）：
        # Worker 不过闸的话，"任意登录用户顺序提交任务"就是一条绕过
        # token 配额的免费通道 —— 那正是配额最该拦的行为。
        # 超限抛 ChatQuotaExceededError，由 Runner 归类为任务失败并写进 failure_reason。
        now = time.time()
        await ensure_chat_quota(token_quota, str(snapshot.actor_id), now=now)
        body = await coordinator.ask(
            user_id=snapshot.actor_id,
            question=snapshot.question,
            session_id=previous.session_id if previous is not None else None,
            actor=principal,
            run_id=previous.id if previous is not None else None,
        )
        await charge_chat_quota(
            token_quota,
            str(snapshot.actor_id),
            body,
            question=snapshot.question,
            now=now,
        )
        return body


async def main() -> int:
    runner = AgentTaskRunner(
        session_factory=SessionFactory,
        handler=answer,
        worker_id=WORKER_ID,
    )
    print(f"{WORKER_ID} 已启动，等待队列任务。", flush=True)
    while True:
        claimed = await runner.run_once()
        if not claimed:
            await asyncio.sleep(1.0)


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        print(f"{WORKER_ID} 已停止。", flush=True)
