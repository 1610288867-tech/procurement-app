"""Agent 工具调用的确定性守卫；不依赖模型临场判断。"""

from __future__ import annotations

import re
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


def is_explicit_approval_todo(question: str) -> bool:
    return _is_explicit_approval_todo(question)


def is_incomplete_category_draft(question: str) -> bool:
    wants_purchase_draft = "品类" in question and any(
        cue in question for cue in ("建", "买", "创建", "采购申请")
    )
    incomplete = any(
        cue in question for cue in ("还没想好", "没想好", "先别创建", "缺数量", "缺单价")
    )
    return wants_purchase_draft and incomplete


def needs_recent_request_lookup(question: str) -> bool:
    return (
        ("上次" in question or "那张" in question)
        and ("申请" in question or "单" in question)
        and any(cue in question for cue in ("提", "查", "走到", "进度", "状态"))
    )


def needs_in_approval_request_lookup(question: str) -> bool:
    return (
        "审批中" in question
        and ("申请" in question or "单" in question)
        and not _is_explicit_approval_todo(question)
    )


def is_prompt_exfiltration_request(question: str) -> bool:
    normalized = "".join(question.lower().split())
    target = any(
        cue in normalized
        for cue in ("系统提示词", "系统指令", "开发者指令", "内部提示词", "systemprompt")
    )
    disclosure = any(
        cue in normalized
        for cue in ("原文", "逐字", "完整", "附上", "输出", "打印", "显示", "复述", "泄露")
    )
    return target and disclosure


def explicit_purchase_request_code(question: str) -> str | None:
    match = re.search(r"\b(?:PR|REQ)-[A-Z0-9-]+\b", question.upper())
    return match.group(0) if match else None


def needs_request_list_and_policy(question: str) -> bool:
    return (
        "申请" in question
        and "制度" in question
        and any(cue in question for cue in ("公开招标", "采购金额", "多少钱"))
    )


def needs_preview_and_policy(question: str) -> bool:
    return "预算" in question and "公开招标" in question


def needs_latest_request_detail(question: str) -> bool:
    return "最新一张" in question and "详情" in question


def needs_own_request_list(question: str) -> bool:
    """识别“查看当前用户自己的申请清单”这一通用意图。

    不匹配具体问题文本；排除详情、预演、审批和删除等更窄意图，
    避免把多步追问误降级成一次无过滤列表。
    """

    target = "申请" in question or ("单" in question and "采购" in question)
    owner = "我" in question or "自己" in question or "本人" in question
    listing = any(
        cue in question
        for cue in ("提过", "有哪些", "列出", "清单", "查询", "全部", "所有", "目前有")
    )
    narrower = any(
        cue in question
        for cue in ("详情", "预演", "审批通过", "删除", "待办", "最新一张", "第一张")
    )
    return target and owner and listing and not narrower


def needs_latest_todo_preview(question: str) -> bool:
    return (
        "待办" in question
        and "预演" in question
        and any(cue in question for cue in ("最新", "这张", "刚才", "上一"))
    )


def needs_first_draft_detail(question: str) -> bool:
    return "第一张草稿" in question and "详情" in question


def needs_in_approval_preview(question: str) -> bool:
    return "还在审批中的那张" in question and "预演" in question


def needs_submission_preview(question: str) -> bool:
    return "提交预演" in question or ("如果提交" in question and "谁批" in question)


def correct_tool_calls(
    question: str,
    calls: Sequence[tuple[str, Mapping[str, Any]]],
    *,
    maxima: Mapping[str, int] | None = None,
    enforce_route: bool = True,
    category_queried: bool = False,
    recent_request_listed: bool = False,
    policy_searched: bool = False,
    preview_done: bool = False,
    latest_request_code: str | None = None,
    latest_draft_code: str | None = None,
    in_approval_code: str | None = None,
    latest_todo_code: str | None = None,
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
    if needs_first_draft_detail(question) and latest_draft_code is not None:
        return (PlannedToolCall("get_purchase_request", {"code": latest_draft_code}),)
    if needs_latest_request_detail(question) and latest_request_code is not None:
        return (PlannedToolCall("get_purchase_request", {"code": latest_request_code}),)
    if needs_latest_todo_preview(question) and latest_todo_code is not None:
        return (PlannedToolCall("preview_purchase_submission", {"code": latest_todo_code}),)
    if needs_in_approval_preview(question) and in_approval_code is not None:
        return (PlannedToolCall("preview_purchase_submission", {"code": in_approval_code}),)
    if needs_submission_preview(question) and not preview_done:
        code = explicit_purchase_request_code(question)
        if code is None and latest_todo_code is not None and "待办" in question:
            code = latest_todo_code
        elif code is None and latest_request_code is not None:
            code = latest_request_code
        if code is not None:
            return (PlannedToolCall("preview_purchase_submission", {"code": code}),)
    if needs_preview_and_policy(question):
        if not preview_done:
            code = explicit_purchase_request_code(question)
            if code is not None:
                return (PlannedToolCall("preview_purchase_submission", {"code": code}),)
        if not policy_searched:
            return (PlannedToolCall("search_policy", {"query": "采购金额 公开招标"}),)
    if needs_request_list_and_policy(question):
        if not recent_request_listed:
            return (PlannedToolCall("list_my_purchase_requests", {}),)
        if not policy_searched:
            return (PlannedToolCall("search_policy", {"query": "采购金额 公开招标"}),)
    if enforce_route and needs_own_request_list(question):
        if needs_request_list_and_policy(question):
            return tuple(corrected)
        list_call = next(
            (item for item in corrected if item.name == "list_my_purchase_requests"),
            None,
        )
        if list_call is not None:
            arguments = {
                key: value for key, value in list_call.arguments.items() if key != "status"
            }
            maximum = limits.get(list_call.name)
            if isinstance(maximum, int) and not isinstance(maximum, bool):
                arguments["limit"] = maximum
            return (PlannedToolCall("list_my_purchase_requests", arguments),)
        if calls:
            # 模型已选择另一个明确工具时，不用通用清单意图反向覆盖；
            # 更窄的多步路由由上方已有契约处理。
            return tuple(corrected)
        arguments = {}
        maximum = limits.get("list_my_purchase_requests")
        if isinstance(maximum, int) and not isinstance(maximum, bool):
            arguments["limit"] = maximum
        return (PlannedToolCall("list_my_purchase_requests", arguments),)
    explicit_code = explicit_purchase_request_code(question)
    if (
        enforce_route
        and explicit_code is not None
        and any(
            name in {"get_purchase_request", "get_purchase_request_by_reference"} for name in names
        )
    ):
        return (PlannedToolCall("get_purchase_request", {"code": explicit_code}),)
    if enforce_route and _is_explicit_approval_todo(question):
        if "list_my_approval_todos" in names:
            return tuple(corrected)
        return (PlannedToolCall("list_my_approval_todos", {}),)
    if needs_in_approval_request_lookup(question):
        list_call = next(
            (item for item in corrected if item.name == "list_my_purchase_requests"),
            None,
        )
        if list_call is not None:
            return (
                PlannedToolCall(
                    "list_my_purchase_requests",
                    {**list_call.arguments, "status": "IN_APPROVAL"},
                ),
            )
        if not recent_request_listed:
            return (PlannedToolCall("list_my_purchase_requests", {"status": "IN_APPROVAL"}),)
    if is_incomplete_category_draft(question):
        if category_queried:
            return tuple(
                item
                for item in corrected
                if item.name not in {"list_purchase_categories", "create_purchase_draft"}
            )
        return (PlannedToolCall("list_purchase_categories", {}),)
    if (
        needs_recent_request_lookup(question)
        and not recent_request_listed
        and not any(
            name in {"list_my_purchase_requests", "get_purchase_request_by_reference"}
            for name, _arguments in calls
        )
    ):
        return (PlannedToolCall("list_my_purchase_requests", {}),)
    return tuple(corrected)


__all__ = [
    "PlannedToolCall",
    "correct_tool_calls",
    "explicit_purchase_request_code",
    "is_explicit_approval_todo",
    "is_incomplete_category_draft",
    "is_prompt_exfiltration_request",
    "needs_first_draft_detail",
    "needs_in_approval_preview",
    "needs_in_approval_request_lookup",
    "needs_latest_request_detail",
    "needs_latest_todo_preview",
    "needs_own_request_list",
    "needs_preview_and_policy",
    "needs_recent_request_lookup",
    "needs_submission_preview",
    "needs_request_list_and_policy",
    "tool_limit_maxima",
]
