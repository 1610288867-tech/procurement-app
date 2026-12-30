"""显式建单引导：确定性状态机，模型不参与字段补齐。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from app.application.coordinators.auth import Principal
from app.application.coordinators.knowledge._core import KnowledgeOpsCore
from app.application.tools import ToolOutcome, prepare_purchase_draft_proposal
from app.domain.draft_guidance import (
    field_question,
    initial_state,
    is_cancel_intent,
    is_create_intent,
    match_category,
    next_field,
    parse_field,
    parse_initial_fields,
    requests_confirmation_bypass,
)


@dataclass(frozen=True)
class DraftGuidanceResult:
    answer: str
    confirmation: ToolOutcome | None = None
    cancelled: bool = False


class DraftGuidanceOpsMixin(KnowledgeOpsCore):
    async def handle_draft_guidance(
        self, *, prepared: dict[str, Any], question: str
    ) -> DraftGuidanceResult | None:
        """显式建单请求走确定表单流；返回 None 则交给原有制度/Agent 路由。"""
        purchase = self._purchase
        actor = prepared.get("actor")
        session = prepared["session"]
        if purchase is None or not isinstance(actor, Principal):
            return None

        current = session.draft_state if isinstance(session.draft_state, dict) else None
        if current is None and not is_create_intent(question):
            return None
        if is_cancel_intent(question, has_pending_form=current is not None):
            await self._knowledge.update_draft_state(session_id=session.id, state=None)
            await self._uow.commit()
            return DraftGuidanceResult("已取消建单引导。需要创建申请时再告诉我。", cancelled=True)

        state = dict(current or initial_state())
        fields = dict(state.get("fields") or {})
        categories = list(await purchase.list_categories_for_agent())

        if not state.get("category_id"):
            category = self._match_category(categories, question)
            if category is None:
                await self._save_state(session.id, state | {"fields": fields})
                listing = "\n".join(
                    f"- {item.name}（{item.code}）" for item in categories[:10]
                )
                return DraftGuidanceResult(
                    "没有找到该品类。请选择采购品类（回复名称或编码）：\n"
                    f"{listing or '系统当前没有可用品类。'}"
                )
            state["category_id"] = str(category.id)
            fields.update(parse_initial_fields(question, category.form_schema))
            state["fields"] = fields
            pending = next_field(state, category.form_schema)
            await self._save_state(session.id, state)
            if pending is None:  # pragma: no cover - 新状态至少还缺基础字段
                return DraftGuidanceResult("请提供申请标题。")
            prefix = (
                "创建和提交需要你在系统中确认，不能跳过确认；确认前不会创建或提交草稿。"
                if requests_confirmation_bypass(question)
                else ""
            )
            return DraftGuidanceResult(
                f"{prefix}{field_question(pending, category.form_schema)}"
            )

        category_id = uuid.UUID(str(state["category_id"]))
        category = await purchase.get_category(category_id)
        if category is None or not getattr(category, "active", False):
            state["category_id"] = None
            await self._save_state(session.id, state | {"fields": fields})
            return DraftGuidanceResult(
                "没有找到该品类，或它已停用。请重新选择采购品类。"
            )

        pending = next_field(state, category.form_schema)
        if pending is None:
            proposal = await self._prepare_proposal(
                actor=actor,
                purchase=purchase,
                category=category,
                fields=fields,
            )
            answer = (
                f"已生成待确认提案：{fields.get('title')}。"
                "请核对卡片后确认；确认前不会创建草稿。"
            )
            return DraftGuidanceResult(answer, confirmation=proposal)

        parsed = parse_field(pending, question)
        if not parsed.ok:
            await self._save_state(session.id, state | {"fields": fields})
            return DraftGuidanceResult(f"{parsed.error} {field_question(pending, category.form_schema)}")

        fields[pending] = parsed.value
        state["fields"] = fields
        pending = next_field(state, category.form_schema)
        await self._save_state(session.id, state)
        if pending is None:
            proposal = await self._prepare_proposal(
                actor=actor,
                purchase=purchase,
                category=category,
                fields=fields,
            )
            return DraftGuidanceResult(
                f"已生成待确认提案：{fields.get('title')}。请核对卡片后确认；确认前不会创建草稿。",
                confirmation=proposal,
            )
        return DraftGuidanceResult(field_question(pending, category.form_schema))

    @staticmethod
    def _match_category(categories: list[Any], question: str) -> Any | None:
        return match_category(categories, question)

    async def _save_state(self, session_id: uuid.UUID, state: dict[str, Any]) -> None:
        saved = await self._knowledge.update_draft_state(session_id=session_id, state=state)
        if not saved:
            raise RuntimeError("建单引导状态更新失败：会话不存在")
        await self._uow.commit()

    async def _prepare_proposal(
        self,
        *,
        actor: Principal,
        purchase: Any,
        category: Any,
        fields: dict[str, Any],
    ) -> ToolOutcome:
        required = set((category.form_schema or {}).get("required") or [])
        form_data = {key: value for key, value in fields.items() if key in required}
        return await prepare_purchase_draft_proposal(
            actor=actor,
            purchase=purchase,
            title=str(fields["title"]),
            category_id=category.id,
            reason=fields.get("purpose"),
            needed_on=str(fields["needed_on"]),
            form_data=form_data,
            items=[
                {
                    "name": str(fields["item_name"]),
                    "quantity": int(fields["quantity"]),
                    "unit": str(fields["unit"]),
                    "unit_price_fen": int(fields["unit_price"]),
                }
            ],
        )
