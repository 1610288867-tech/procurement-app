"""H-010 面板的只读聚合仓库；不写业务表。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.enums import ChatMessageRole
from app.infrastructure.records.agent_run import AgentRunRecord
from app.infrastructure.records.knowledge import ChatMessageRecord

RECENT_LIMIT = 1000


class AiMetricsRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def recent_chat_rows(self, *, limit: int = RECENT_LIMIT) -> list[dict[str, Any]]:
        statement = (
            select(
                ChatMessageRecord.content,
                ChatMessageRecord.used_model,
                ChatMessageRecord.answer_type,
                ChatMessageRecord.citation_problems,
                ChatMessageRecord.retrieval_ms,
                ChatMessageRecord.model_ms,
                ChatMessageRecord.prompt_tokens,
                ChatMessageRecord.completion_tokens,
                ChatMessageRecord.estimated_cost_micros,
            )
            .where(ChatMessageRecord.role == ChatMessageRole.ASSISTANT.value)
            .order_by(ChatMessageRecord.created_at.desc(), ChatMessageRecord.id.desc())
            .limit(max(1, min(limit, RECENT_LIMIT)))
        )
        rows = (await self.session.execute(statement)).all()
        keys = statement.selected_columns.keys()
        return [dict(zip(keys, row, strict=True)) for row in rows]

    async def recent_agent_rows(self, *, limit: int = RECENT_LIMIT) -> list[dict[str, Any]]:
        statement = (
            select(AgentRunRecord.status, AgentRunRecord.stop_reason, AgentRunRecord.trace)
            .order_by(AgentRunRecord.created_at.desc(), AgentRunRecord.id.desc())
            .limit(max(1, min(limit, RECENT_LIMIT)))
        )
        rows = (await self.session.execute(statement)).all()
        keys = statement.selected_columns.keys()
        return [dict(zip(keys, row, strict=True)) for row in rows]
