"""C-04 的确定性建单前置状态；不依赖模型临场判断是否缺信息。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

_DATE_PATTERN = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_QUANTITY_PATTERN = re.compile(r"(\d+)\s*(台|个|件|只|支|盒|包|箱|桶|本)")
_PRICE_PATTERN = re.compile(r"(\d+(?:\.\d+)?)\s*元")
_PURPOSE_PATTERN = re.compile(r"用途(?:填|是|为|：|:)?\s*[“\"]?([^，。；”\"]+)")


@dataclass(frozen=True)
class DraftReadiness:
    category_known: bool
    title_known: bool
    purpose_known: bool
    quantity_known: bool
    unit_known: bool
    unit_price_known: bool
    needed_on_known: bool
    allow_create: bool
    missing_fields: tuple[str, ...]


def _intent_text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def assess_draft_readiness(
    question: str,
    *,
    category_id: str | None,
    draft_intent: dict[str, Any] | None = None,
) -> DraftReadiness:
    """从用户原文和模型提取的 intent 判定是否允许生成待确认提案。"""

    intent = draft_intent or {}
    text = question or ""
    category_known = bool(category_id)
    title_known = bool(_intent_text(intent.get("title")))
    purpose_match = _PURPOSE_PATTERN.search(text)
    purpose_known = bool(_intent_text(intent.get("purpose"))) or bool(purpose_match)
    quantity_known = False
    unit_known = bool(_intent_text(intent.get("unit")))
    quantity_match = _QUANTITY_PATTERN.search(text)
    if intent.get("quantity") is not None and int(intent["quantity"]) > 0:
        quantity_known = True
    if quantity_match:
        quantity_known = True
        unit_known = unit_known or bool(quantity_match.group(2))
    unit_price_known = bool(
        isinstance(intent.get("unit_price_fen"), int)
        and not isinstance(intent.get("unit_price_fen"), bool)
        and int(intent["unit_price_fen"]) > 0
    ) or bool(_PRICE_PATTERN.search(text))
    needed_on_known = bool(_intent_text(intent.get("needed_on"))) or bool(
        _DATE_PATTERN.search(text)
    )

    checks = {
        "category_id": category_known,
        "title": title_known,
        "purpose": purpose_known,
        "quantity": quantity_known,
        "unit": unit_known,
        "unit_price": unit_price_known,
        "needed_on": needed_on_known,
    }
    allow_create = all(checks.values())
    return DraftReadiness(
        category_known=category_known,
        title_known=title_known,
        purpose_known=purpose_known,
        quantity_known=quantity_known,
        unit_known=unit_known,
        unit_price_known=unit_price_known,
        needed_on_known=needed_on_known,
        allow_create=allow_create,
        missing_fields=tuple(name for name, known in checks.items() if not known),
    )


__all__ = ["DraftReadiness", "assess_draft_readiness"]
