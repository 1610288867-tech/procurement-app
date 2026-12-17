"""会话列表、消息与短期记忆（原 knowledge.py 逐字迁入）。"""

from __future__ import annotations

import uuid
from typing import Any

from app.application.coordinators.knowledge._core import KnowledgeOpsCore
from app.application.coordinators.knowledge._shared import (
    TITLE_LENGTH,
)
from app.application.ports import (
    ChatMessage,
)
from app.domain.agent_context import AGENT_HISTORY_MAX_MESSAGES
from app.errors import NotFoundError


class SessionsOpsMixin(KnowledgeOpsCore):
    async def _recent_history(
        self,
        *,
        session_id: uuid.UUID,
        limit: int = AGENT_HISTORY_MAX_MESSAGES,
    ) -> list[ChatMessage]:
        """取同一会话里最近几条消息，当作**短期记忆**喂给 Agent。

        ⚠️ 这是本次改动**顺手补上的一个真缺口**：`run_agent` 的 `history`
        参数一直存在、却**从来没人传过** —— 于是 Agent 连"那第 2 张单子呢"
        这种追问都接不上（而 `chat_messages` 表与 `list_messages` 本来就有）。

        `limit` 数的是**消息条数**（一问一答算两条），除 2 才是"几轮对话"。
        取 6 = 最近 3 轮：再多会让上下文变长，而 Agent 的轮次上限本来就只有 4 ——
        把 token 花在更早的对话上不划算。

        工具调用与结果**不在这里**（它们在 `agent_runs.trace`），
        所以重建不出完整的工具上下文；但"上一句问了什么、答了什么"
        已经足够让追问接上，也不会误导模型以为工具结果还在。
        """
        rows = await self._knowledge.recent_messages(session_id, limit=limit)
        history: list[ChatMessage] = []
        for record in rows[-limit:]:
            role = "assistant" if record.role == "ASSISTANT" else "user"
            content = (record.content or "").strip()
            if content:
                history.append(ChatMessage(role=role, content=content))
        # 最后一条是**这次刚追加进去的问题**（`_prepare` 里写的）——
        # 它会由 `run_agent` 自己再作为 `user` 消息加一次，留着就重复了。
        # 重复的问题会让模型以为用户问了两遍。
        if history and history[-1].role == "user":
            history.pop()
        return history

    # ------------------------------------------------------------------ 会话

    async def list_sessions(self, *, user_id: uuid.UUID) -> list[dict[str, Any]]:
        sessions = await self._knowledge.list_sessions(user_id=user_id)
        return [
            {
                "id": str(session.id),
                "title": session.title,
                "created_at": session.created_at.isoformat(),
            }
            for session in sessions
        ]

    async def session_messages(
        self, *, user_id: uuid.UUID, session_id: uuid.UUID
    ) -> list[dict[str, Any]]:
        session = await self._knowledge.get_session(session_id)
        if session is None or session.user_id != user_id:
            # 别人的会话一律 404（不告诉它存在）—— 与全项目的可见范围口径一致
            raise NotFoundError(f"会话不存在：{session_id}")
        messages = await self._knowledge.list_messages(session_id)
        return [
            {
                "id": str(message.id),
                "role": message.role,
                "content": message.content,
                "seq": message.seq,
                "sources": message.sources,
                "citation_problems": message.citation_problems,
                "used_model": message.used_model,
                "top_score": message.top_score,
                "created_at": message.created_at.isoformat(),
            }
            for message in messages
        ]

    async def save_feedback(
        self,
        *,
        user_id: uuid.UUID,
        message_id: uuid.UUID,
        rating: int,
        comment: str | None,
    ) -> dict[str, Any]:
        """写入当前用户对自己可见回答的唯一有效反馈（H-008）。"""
        message = await self._knowledge.visible_assistant_message(
            message_id=message_id, user_id=user_id
        )
        if message is None:
            raise NotFoundError("回答不存在，或不属于当前账号")
        record = await self._knowledge.upsert_feedback(
            message_id=message.id,
            user_id=user_id,
            rating=rating,
            comment=(comment or "").strip() or None,
        )
        await self._uow.commit()
        return {
            "message_id": str(message.id),
            "rating": record.rating,
            "comment": record.comment,
            "updated_at": record.updated_at.isoformat(),
        }

    async def list_bad_cases(
        self,
        *,
        session_id: uuid.UUID | None = None,
        limit: int,
        offset: int,
    ) -> dict[str, Any]:
        """管理端坏例池只读视图；导出草稿仍由专门脚本另做。"""
        rows, total = await self._knowledge.list_bad_cases(
            session_id=session_id, limit=limit, offset=offset
        )
        items = []
        for feedback, answer, chat, question in rows:
            items.append(
                {
                    "message_id": str(answer.id),
                    "session_id": str(chat.id),
                    "session_title": chat.title,
                    "question": question,
                    "answer": answer.content,
                    "sources": answer.sources,
                    "rating": feedback.rating,
                    "comment": feedback.comment,
                    "used_model": answer.used_model,
                    "created_at": feedback.created_at.isoformat(),
                    "updated_at": feedback.updated_at.isoformat(),
                }
            )
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    # ------------------------------------------------------------------ 提问（核心）

    async def _ensure_session(
        self,
        *,
        user_id: uuid.UUID,
        session_id: uuid.UUID | None,
        question: str,
        repo: Any | None = None,
    ) -> Any:
        """拿到会话；没给就新建一个，标题取问题的前若干字。

        会话**归属校验**在这里：给了别人的 session_id 一律 404，
        不能把问题追加到别人的会话里（那既是越权、也会把两个人的对话混在一起）。

        「repo」参数（2026-12-05 P1）：允许在独立事务的仓储上重放同一套
        get-or-create + 归属校验——qa 的会话种子持久化用它（缺省仍是请求事务）。
        """
        repo = repo or self._knowledge
        if session_id is None:
            return await repo.create_session(
                user_id=user_id, title=question[:TITLE_LENGTH]
            )
        session = await repo.get_session(session_id)
        if session is None or session.user_id != user_id:
            raise NotFoundError(f"会话不存在：{session_id}")
        return session

