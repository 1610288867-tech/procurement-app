"""显式建单意图的确定性引导；不依赖模型临场判断。"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

_CREATE_CUES = ("帮我创建", "帮我建", "新建采购申请", "创建采购申请", "我要采购")
_CANCEL_CUES = ("取消", "不建了", "放弃")
_QUANTITY = re.compile(r"^\s*(\d+)\s*(?:台|个|件|只|支|盒|包|箱|桶|本)?\s*$")
_PRICE = re.compile(r"^\s*(\d+(?:\.\d{1,2})?)\s*(?:元|块)?\s*$")


@dataclass(frozen=True)
class ParsedField:
    ok: bool
    value: Any = None
    error: str = ""


def is_create_intent(question: str) -> bool:
    """只识别明确的建单请求；制度问法不进表单状态。"""
    normalized = question.strip()
    return any(cue in normalized for cue in _CREATE_CUES)


def is_cancel_intent(question: str) -> bool:
    normalized = question.strip().lower()
    return any(cue in normalized for cue in _CANCEL_CUES)


def initial_state() -> dict[str, Any]:
    return {"stage": "collecting", "category_id": None, "fields": {}}


def field_order(schema: Mapping[str, Any] | None) -> tuple[str, ...]:
    """品类决定动态必填项；purpose 既是建单用途，也是常见表单字段。"""
    required: list[str] = []
    if schema:
        raw = schema.get("required")
        if isinstance(raw, list):
            required = [str(item) for item in raw if str(item) != "purpose"]
    return (
        "category",
        "title",
        *required,
        "item_name",
        "quantity",
        "unit",
        "unit_price",
        "needed_on",
        "purpose",
    )


def next_field(state: Mapping[str, Any], schema: Mapping[str, Any] | None) -> str | None:
    fields = state.get("fields")
    if not isinstance(fields, dict):
        return None
    for name in field_order(schema):
        if name == "category":
            if not state.get("category_id"):
                return "category"
            continue
        if fields.get(name) in ("", None):
            return name
    return None


def field_question(name: str, schema: Mapping[str, Any] | None) -> str:
    if name == "category":
        return "请选择采购品类。"
    if name == "title":
        return "请提供申请标题（例如：采购办公用笔记本电脑）。"
    if name == "purpose":
        return "请说明采购用途。"
    if name == "item_name":
        return "请提供第一行明细名称。"
    if name == "quantity":
        return "请提供数量（正整数）。"
    if name == "unit":
        return "请提供单位（例如：台、个、件）。"
    if name == "unit_price":
        return "请提供单价（元，最多两位小数）。"
    if name == "needed_on":
        return "请提供需求日期（YYYY-MM-DD）。"
    label = _form_label(name, schema)
    return f"请提供 {label}。"


def _form_label(name: str, schema: Mapping[str, Any] | None) -> str:
    if not schema:
        return name
    properties = schema.get("properties")
    if isinstance(properties, Mapping):
        definition = properties.get(name)
        if isinstance(definition, Mapping):
            title = definition.get("title")
            if isinstance(title, str) and title.strip():
                return title.strip()
    return name


def parse_field(name: str, text: str) -> ParsedField:
    value = text.strip()
    if name in {"category", "title", "purpose", "item_name", "unit"} or name.startswith("form:"):
        if not value:
            return ParsedField(False, error="内容不能为空")
        return ParsedField(True, value=value)
    if name == "quantity":
        match = _QUANTITY.match(value)
        if match is None:
            return ParsedField(False, error="数量必须是正整数")
        number = int(match.group(1))
        if number <= 0 or number > 1_000_000:
            return ParsedField(False, error="数量必须是 1–1000000 的整数")
        return ParsedField(True, value=number)
    if name == "unit_price":
        match = _PRICE.match(value)
        if match is None:
            return ParsedField(False, error="单价必须是大于 0 的金额（元，最多两位小数）")
        try:
            yuan = Decimal(match.group(1))
        except InvalidOperation:
            return ParsedField(False, error="单价必须是大于 0 的金额（元，最多两位小数）")
        if yuan <= 0 or yuan > Decimal("10000000"):
            return ParsedField(False, error="单价必须是大于 0 且不超过 10000000 元")
        return ParsedField(True, value=int(yuan * 100))
    if name == "needed_on":
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return ParsedField(False, error="需求日期必须使用 YYYY-MM-DD 格式")
        return ParsedField(True, value=value)
    return ParsedField(False, error=f"未知字段：{name}")


__all__ = [
    "ParsedField",
    "field_order",
    "field_question",
    "initial_state",
    "is_cancel_intent",
    "is_create_intent",
    "next_field",
    "parse_field",
]
