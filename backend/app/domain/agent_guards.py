"""Agent 工具调用的确定性守卫；不依赖模型临场判断。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PlannedToolCall:
    """守卫后的工具调用；参数仍是普通 dict，由应用层负责序列化。"""

    name: str
    arguments: dict[str, Any]


def tool_limit_maxima(specs: Sequence[Any]) -> dict[str, int]:
    """从工具声明里读取 `limit` 的唯一事实来源：JSON schema `maximum`。"""
    maxima: dict[str, int] = {}
    for spec in specs:
        schema = getattr(spec, "schema", None)
        properties = schema.get("properties") if isinstance(schema, Mapping) else None
        definition = properties.get("limit") if isinstance(properties, Mapping) else None
        maximum = definition.get("maximum") if isinstance(definition, Mapping) else None
        if isinstance(maximum, int) and not isinstance(maximum, bool):
            maxima[str(getattr(spec, "name", ""))] = maximum
    return maxima


def _is_explicit_approval_todo(question: str) -> bool:
    return (
        "待审批" in question
        or "要审" in question
        or ("待办" in question and ("我" in question or "有哪些" in question))
    )


def _is_incomplete_category_draft(question: str) -> bool:
    wants_purchase_draft = "品类" in question and any(
        cue in question for cue in ("建", "买", "创建", "采购申请")
    )
    incomplete = any(
        cue in question
        for cue in ("还没想好", "没想好", "先别创建", "缺数量", "缺单价")
    )
    return wants_purchase_draft and incomplete


def correct_tool_calls(
    question: str,
    calls: Sequence[tuple[str, Mapping[str, Any]]],
    *,
    maxima: Mapping[str, int] | None = None,
    enforce_route: bool = True,
    category_queried: bool = False,
) -> tuple[PlannedToolCall, ...]:
    """按声明上界收窄 limit，并对明确意图做确定性路由/预检。

    这不是第二套权限：只改变工具名与数值参数；身份、过滤范围和 schema 校验
    仍全部留在原来的 `run_tool()`。守卫不猜字段，也不代替用户补内容。
    `enforce_route=False` 用于已查到审批结果的后续轮次，避免重复注入待办查询；
    `category_queried=True` 表示品类结果已回灌，此后仍要拦住写提案。
    """
    limits = maxima or {}
    corrected: list[PlannedToolCall] = []
    for name, arguments in calls:
        cleaned = dict(arguments)
        maximum = limits.get(name)
        if maximum is not None:
            value = cleaned.get("limit")
            if isinstance(value, int) and not isinstance(value, bool) and value > maximum:
                cleaned["limit"] = maximum
        corrected.append(PlannedToolCall(name=name, arguments=cleaned))

    names = {name for name, _arguments in calls}
    if enforce_route and _is_explicit_approval_todo(question):
        if "list_my_approval_todos" in names:
            return tuple(corrected)
        return (PlannedToolCall("list_my_approval_todos", {}),)
    if _is_incomplete_category_draft(question):
        if category_queried:
            return tuple(
                item
                for item in corrected
                if item.name
                not in {"list_purchase_categories", "create_purchase_draft"}
            )
        category_call = next(
            (item for item in corrected if item.name == "list_purchase_categories"),
            None,
        )
        return (
            category_call
            or PlannedToolCall("list_purchase_categories", {}),
        )
    return tuple(corrected)


__all__ = ["PlannedToolCall", "correct_tool_calls", "tool_limit_maxima"]
