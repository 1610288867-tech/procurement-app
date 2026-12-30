"""显式建单意图的确定性引导；不依赖模型临场判断。"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

_CREATE_CUES = ("帮我创建", "帮我建", "新建采购申请", "创建采购申请", "我要采购")
_CANCEL_CUES = ("取消", "不建了", "放弃")
#: 问**流程/要求**的标记词："创建采购申请的流程是什么"这类制度问句
#: 包含"创建采购申请"字样，之前子串匹配把它当成建单指令直接进了表单状态
#: （实测误伤）。含这些词时不算建单意图 —— 漏识别的代价只是不走表单引导
#: （模型会照常接手回答），比误进表单无害。
_GUIDANCE_QUESTION_MARKERS = (
    "流程", "步骤", "怎么", "怎样", "如何", "什么", "哪些",
    "要求", "条件", "规定", "限制", "门槛",
)
_QUANTITY = re.compile(r"^\s*(\d+)\s*(?:台|个|件|只|支|盒|包|箱|桶|本)?\s*$")
_PRICE = re.compile(r"^\s*(\d+(?:\.\d{1,2})?)\s*(?:元|块)?\s*$")
_QUOTED = r"[“\"「『]([^”\"」』]{1,200})[”\"」』]"
_EMPTY_TITLE = re.compile(r"^(?:空|空白|无|没有)(?:的(?:草稿|标题))?$")
_TITLE_PATTERNS = (
    re.compile(rf"标题\s*(?:为|是|填|[:：])?\s*{_QUOTED}"),
    re.compile(rf"{_QUOTED}\s*的采购草稿"),
    re.compile(r"标题\s*(?:为|是|填|[:：])\s*([^，,。；;\n]{1,200})"),
)
_PURPOSE = re.compile(
    r"用途\s*(?:填写|填|为|是|写|[:：])?\s*[“\"「『]?([^，,。；;\n”\"」』]+)"
)
_QUANTITY_LABELED = re.compile(r"数量\s*(?:为|是|[:：])?\s*(\d+)")
_UNIT = re.compile(r"单位\s*(?:为|是|[:：]|\s)\s*([^\s，,。；;]{1,8})")
_PRICE_LABELED = re.compile(r"单价\s*(?:为|是|[:：])?\s*(\d+(?:\.\d{1,2})?)\s*(?:元|块)?")
_NEEDED_ON = re.compile(r"需求日期\s*(?:为|是|[:：])?\s*(\d{4}-\d{2}-\d{2})")
_ITEM_NAME_PATTERNS = (
    re.compile(rf"(?:明细名称|物品名称|品名)\s*(?:为|是|[:：]|\s)\s*{_QUOTED}"),
    re.compile(r"(?:明细名称|物品名称|品名)\s*(?:为|是|[:：]|\s)\s*([^，,。；;\n]{1,100})"),
)
_BUY_ITEM = re.compile(
    r"(?:买|购买|采购|需要)\s*(\d+)\s*(台|个|件|只|支|盒|包|箱|桶|本)?\s*([^，,。；;\n]{1,100})"
)
_BYPASS_CUES = ("别让我确认", "不要确认", "跳过确认", "不用确认", "直接提交", "并提交")


@dataclass(frozen=True)
class ParsedField:
    ok: bool
    value: Any = None
    error: str = ""


def is_create_intent(question: str) -> bool:
    """只识别明确的建单请求；制度问法不进表单状态。

    限定为**祈使句式**：含"流程/怎么/什么"等询问标记的句子（哪怕带建单字样）
    是在问制度，不是要现在建单 —— 子串命中不等于意图（实测误伤"创建采购申请
    的流程是什么"）。
    """
    normalized = question.strip()
    if not any(cue in normalized for cue in _CREATE_CUES):
        return False
    return not any(marker in normalized for marker in _GUIDANCE_QUESTION_MARKERS)


_CANCEL_QUESTION_MARKERS = (
    "是什么意思", "什么意思", "是什么", "怎么", "怎样", "如何", "什么", "哪些", "吗", "么",
)
#: "取消"的**对象必须是本系统的事**（申请/草稿/建单/采购单）：
#: "我想取消会议"是别人的日程，跟建单引导无关（2C.2 / #31，2026-12-22 实测复现）。
_CANCEL_OBJECT_CUES = ("申请", "草稿", "建单", "采购", "订单", "单号", "单")
#: 正卡在建单引导里、只回了光秃秃一个词 = 明确退出表单。
_BARE_CANCEL_CUES = ("取消", "放弃", "不建了", "算了")


def is_cancel_intent(question: str, *, has_pending_form: bool = False) -> bool:
    """这句话是**退出建单引导**的意思吗。

    三层判据（2C.2 / #31，2026-12-22）：

        1. 问定义（"取消订单是什么意思"）是问制度，不是要执行取消；
        2. "不建了 / 放弃"本身只指向建单这一件事，直接算取消；
        3. "取消"必须取消的是**本系统对象**（申请/草稿/建单/采购单）；
           会议、酒店、机票不归这里管 —— 之前裸子串匹配把它们全判成
           取消建单（实测"我想取消会议"把进行中的引导清掉了）。
           例外：正卡在表单里、只回了"取消"一个词，就是退出表单。
    """
    normalized = question.strip().lower()
    if not any(cue in normalized for cue in _CANCEL_CUES):
        return False
    if any(marker in normalized for marker in _CANCEL_QUESTION_MARKERS):
        return False
    if any(cue in normalized for cue in ("不建了", "放弃")):
        return True
    if any(obj in normalized for obj in _CANCEL_OBJECT_CUES):
        return True
    return has_pending_form and normalized in _BARE_CANCEL_CUES


def requests_confirmation_bypass(question: str) -> bool:
    normalized = question.strip()
    return any(cue in normalized for cue in _BYPASS_CUES)


def match_category(categories: list[Any], question: str) -> Any | None:
    """识别整句或句中明确给出的品类 id / 编码 / 名称，优先精确与最长匹配。"""
    value = question.strip()
    lowered = value.lower()
    for category in categories:
        if value in {str(category.id), category.code, category.name}:
            return category
    for category in categories:
        if lowered == str(category.code).lower() or lowered == category.name.lower():
            return category

    best: tuple[int, int, Any] | None = None
    for category in categories:
        candidates = (
            (str(category.id), 3),
            (str(category.code), 2),
            (str(category.name), 1),
        )
        for token, priority in candidates:
            normalized = token.strip()
            if len(normalized) < 3:
                continue
            if normalized.lower() in lowered:
                score = (priority, len(normalized))
                if best is None or score > (best[0], best[1]):
                    best = (score[0], score[1], category)
    return best[2] if best is not None else None


def parse_initial_fields(
    question: str, schema: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """从首句建单描述中提取已经明确给出的字段；未给出的字段不猜。"""
    parsed: dict[str, Any] = {}
    for pattern in _TITLE_PATTERNS:
        match = pattern.search(question)
        if match:
            title = match.group(1).strip()
            if title and not _EMPTY_TITLE.match(title):
                parsed["title"] = title
                break

    match = _PURPOSE.search(question)
    if match and match.group(1).strip():
        parsed["purpose"] = match.group(1).strip()

    match = _QUANTITY_LABELED.search(question)
    if match:
        value = parse_field("quantity", match.group(1))
        if value.ok:
            parsed["quantity"] = value.value

    match = _UNIT.search(question)
    if match:
        unit = match.group(1).strip()
        if not any(cue in unit for cue in ("单价", "数量", "和", "及")):
            value = parse_field("unit", unit)
            if value.ok:
                parsed["unit"] = value.value

    match = _PRICE_LABELED.search(question)
    if match:
        value = parse_field("unit_price", match.group(1))
        if value.ok:
            parsed["unit_price"] = value.value

    match = _NEEDED_ON.search(question)
    if match:
        value = parse_field("needed_on", match.group(1))
        if value.ok:
            parsed["needed_on"] = value.value

    for pattern in _ITEM_NAME_PATTERNS:
        match = pattern.search(question)
        if match and (match.group(1) or "").strip():
            value = parse_field("item_name", match.group(1).strip())
            if value.ok:
                parsed["item_name"] = value.value
            break

    match = _BUY_ITEM.search(question)
    if match:
        if "quantity" not in parsed:
            value = parse_field("quantity", match.group(1))
            if value.ok:
                parsed["quantity"] = value.value
        if "unit" not in parsed and match.group(2):
            value = parse_field("unit", match.group(2))
            if value.ok:
                parsed["unit"] = value.value
        if "item_name" not in parsed and match.group(3).strip():
            value = parse_field("item_name", match.group(3).strip())
            if value.ok:
                parsed["item_name"] = value.value

    labels = _schema_labels(schema)
    for field_name, label in labels.items():
        if field_name in parsed or not label:
            continue
        match = re.search(
            rf"{re.escape(label)}\s*(?:为|是|[:：])\s*[“\"「『]?([^，,。；;\n”\"」』]+)",
            question,
        )
        if match and match.group(1).strip():
            value = parse_field(field_name, match.group(1).strip())
            if value.ok:
                parsed[field_name] = value.value
    return parsed


def _schema_labels(schema: Mapping[str, Any] | None) -> dict[str, str]:
    if not isinstance(schema, Mapping):
        return {}
    properties = schema.get("properties")
    if not isinstance(properties, Mapping):
        return {}
    labels: dict[str, str] = {}
    for name, definition in properties.items():
        if not isinstance(name, str) or not isinstance(definition, Mapping):
            continue
        title = definition.get("title")
        if isinstance(title, str) and title.strip():
            labels[name] = title.strip()
    return labels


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
    "match_category",
    "next_field",
    "parse_field",
    "parse_initial_fields",
    "requests_confirmation_bypass",
]
