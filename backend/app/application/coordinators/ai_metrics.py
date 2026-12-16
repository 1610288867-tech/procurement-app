"""AI/Agent 面板的只读用例（H-010）。"""

from __future__ import annotations

from app.domain.ai_metrics import build_ai_metrics
from app.infrastructure.repositories.ai_metrics_repo import (
    RECENT_LIMIT,
    AiMetricsRepository,
)


class AiMetricsCoordinator:
    def __init__(self, *, repository: AiMetricsRepository) -> None:
        self._repository = repository

    async def panel(self, *, limit: int = RECENT_LIMIT) -> dict[str, object]:
        chat_rows = await self._repository.recent_chat_rows(limit=limit)
        agent_rows = await self._repository.recent_agent_rows(limit=limit)
        return build_ai_metrics(chat_rows=chat_rows, agent_rows=agent_rows)
