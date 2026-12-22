"""五个 Mixin 共享的属性与方法声明（仅供类型检查）。

运行时赋值只发生在组合类 KnowledgeCoordinator.__init__；这里不做任何逻辑，
让每个 Mixin 文件在 mypy 单独检查时能看到共享属性与跨 Mixin 方法的类型。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from app.application.coordinators.approval import ApprovalCoordinator
from app.application.coordinators.purchase import PurchaseCoordinator
from app.domain.agent_guards import (
    needs_first_draft_detail,
    needs_in_approval_preview,
    needs_latest_request_detail,
)
from app.infrastructure.repositories.agent_run_repo import AgentRunRepository
from app.infrastructure.repositories.knowledge_repo import KnowledgeRepository

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


class KnowledgeOpsCore:
    # 运行时由组合类 __init__ 赋值；这里只做类型声明
    _knowledge: KnowledgeRepository
    _store: ObjectStorePort
    _chat: ChatModelPort
    _embedder: EmbeddingPort
    _uow: UnitOfWork
    _top_k: int
    _min_score: float
    _strong_score: float
    _source_prefix: str
    _price_config: str
    _purchase: PurchaseCoordinator | None
    _approval: ApprovalCoordinator | None
    _session: AsyncSession | None
    _audit: AuditTrail | None
    _run_repo: AgentRunRepository

    # ---- 跨 Mixin 方法（宽签名；真实实现在各自文件里）----
    _agent_run: Callable[..., Any]
    _finish_run: Callable[..., Any]
    _rewrite_context: Callable[..., Any]
    _recent_history: Callable[..., Any]
    _ensure_session: Callable[..., Any]
    _source_payload: Callable[..., Any]
    _answer_from_policy: Callable[..., Any]
    _model_generated: Callable[..., Any]
    _reason: Callable[..., Any]
    _to_source: Callable[..., Any]
    _policy_searcher: Callable[..., Any]
    _retrieve_rows: Callable[..., Any]
    _absorb_agent_sources: Callable[..., Any]
    _answer_with_agent: Callable[..., Any]
    _done_payload: Callable[..., Any]
    _collect_agent: Callable[..., Any]
    _settle_agent_answer: Callable[..., Any]
    _principal_for: Callable[..., Any]
    _finish: Callable[..., Any]
    _record_failure: Callable[..., Any]
    handle_draft_guidance: Callable[..., Any]

    async def _followup_resume_trace(
        self, *, session_id: uuid.UUID, question: str
    ) -> list[dict[str, Any]]:
        if not (
            needs_latest_request_detail(question)
            or needs_first_draft_detail(question)
            or needs_in_approval_preview(question)
        ):
            return []
        for run in await self._run_repo.recent_for_session(session_id=session_id):
            trace = list(run.trace or [])
            if any(
                item.get("kind") == "tool_result"
                and isinstance(item.get("payload"), dict)
                and isinstance(item["payload"].get("requests"), list)
                for item in trace
            ):
                return trace
        return []


if TYPE_CHECKING:
    from app.application.coordinators.audit import AuditTrail
    from app.application.ports import ChatModelPort, EmbeddingPort, ObjectStorePort, UnitOfWork
