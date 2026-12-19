"""Agent 工具调用的确定性守卫；不依赖模型临场判断。"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from app.domain.session_memory import is_memory_recall

_QUOTED_TITLE_PATTERNS = (
    re.compile(r"标题(?:中)?(?:含|包含|为|是|叫|带)[：:\s]*[“\"「『]([^”\"」』]{1,80})[”\"」』]"),
    re.compile(r"标题(?:中)?(?:含|包含|为|是|叫|带)[：:\s]*([^\s，,。；;的]{2,40})"),
)
_AMOUNT_SELECTOR = re.compile(r"金额\s*(?:为|是|[:：])?\s*(\d+(?:\.\d{1,2})?)\s*元?")
_REQUEST_NO_SELECTOR = re.compile(r"编号\s*([0-9A-Za-z_-]{1,20})")
_DRAFT_TOKEN = re.compile(r"([\u4e00-\u9fffA-Za-z]+[A-Za-z0-9_-]{0,16})")
_LISTING_CUES = ("列出", "清单", "所有", "全部", "全部列出", "不要漏", "20张", "20 张")
_POLICY_CONTEXT_CUES = ("公开招标", "制度", "门槛", "规定", "审批权限")
_SUBMITTED_LOOKUP_CUES = ("提交后", "提交过", "已提交", "提交了")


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


def needs_request_detail_and_policy(question: str) -> bool:
    """单号详情金额与制度门槛比较，必须先查真实单据再查制度。"""
    if needs_preview_and_policy(question):
        return False
    has_detail_target = explicit_purchase_request_code(question) is not None or (
        "单号" in question and ("申请" in question or "单" in question)
    )
    return has_detail_target and any(cue in question for cue in _POLICY_CONTEXT_CUES)


def targeted_request_title(question: str) -> str | None:
    for pattern in _QUOTED_TITLE_PATTERNS:
        match = pattern.search(question)
        if match and match.group(1).strip():
            return match.group(1).strip()
    return None


def targeted_request_amount(question: str) -> str | None:
    match = _AMOUNT_SELECTOR.search(question)
    if not match:
        return None
    raw = match.group(1)
    try:
        return f"{Decimal(raw):.2f}"
    except InvalidOperation:
        return None


def targeted_request_number(question: str) -> str | None:
    match = _REQUEST_NO_SELECTOR.search(question)
    return match.group(1) if match else None


def needs_own_request_total(question: str) -> bool:
    return bool(
        re.search(r"(?:一共有?多少|共有多少|多少张|有几张).{0,8}(?:申请|采购单)", question)
    ) and ("我" in question or "自己" in question or "名下" in question)


def needs_oldest_request_lookup(question: str) -> bool:
    if not ("申请" in question or "采购单" in question or "单号" in question):
        return False
    return ("最早" in question or "最早一张" in question) and any(
        cue in question for cue in ("单号", "找出来", "编号", "哪张", "是什么")
    )


def needs_request_pagination(question: str) -> bool:
    return needs_oldest_request_lookup(question) or any(
        cue in question
        for cue in ("下一页", "下一批", "翻页", "更早的申请", "更早的采购")
    )


def needs_duplicate_title_lookup(question: str) -> bool:
    return (
        "同名" in question
        and ("申请" in question or "采购单" in question)
        and any(cue in question for cue in ("分别", "各自", "两张", "它们", "单号和金额"))
    )


def needs_targeted_request_lookup(question: str) -> bool:
    """按标题、金额、提交后、最近一张等条件定位单张申请，走完整列表后筛选。"""
    if "详情" in question or needs_request_detail_and_policy(question):
        return False
    if any(cue in question for cue in _LISTING_CUES):
        return False
    if targeted_request_title(question):
        return True
    if targeted_request_amount(question) and not any(
        cue in question for cue in ("公开招标", "门槛", "制度规定", "依据")
    ):
        return True
    if targeted_request_number(question):
        return True
    if any(cue in question for cue in ("最近一张", "最新一张")) and any(
        cue in question for cue in ("标题", "单号", "是什么", "金额", "状态")
    ):
        return True
    if any(cue in question for cue in _SUBMITTED_LOOKUP_CUES) and (
        "那张" in question or "草稿" in question
    ):
        return True
    return "第一张草稿" in question and any(
        cue in question for cue in ("标题", "金额", "单号", "是什么")
    )


def needs_business_data_query(question: str) -> bool:
    """识别需要真实业务数据的提问；用于在制度直答前优先交给 Agent。"""
    if any(
        predicate(question)
        for predicate in (
            needs_preview_and_policy,
            needs_request_list_and_policy,
            needs_request_detail_and_policy,
            needs_own_request_total,
            needs_request_pagination,
            needs_duplicate_title_lookup,
            needs_targeted_request_lookup,
            needs_own_request_list,
            needs_recent_request_lookup,
            needs_in_approval_request_lookup,
        )
    ):
        return True
    if explicit_purchase_request_code(question) is not None:
        return True
    entity = any(cue in question for cue in ("申请", "采购单", "草稿", "待办"))
    owner = any(
        cue in question for cue in ("我", "名下", "自己", "最近一张", "最新一张", "那张")
    )
    return entity and owner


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
    request_detail_fetched: bool = False,
    last_list_total: int | None = None,
    last_list_returned: int | None = None,
    last_list_offset: int | None = None,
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
    if needs_request_detail_and_policy(question):
        if not request_detail_fetched:
            code = explicit_purchase_request_code(question)
            if code is not None:
                return (PlannedToolCall("get_purchase_request", {"code": code}),)
        if not policy_searched:
            return (PlannedToolCall("search_policy", {"query": "采购金额 公开招标"}),)
        return tuple(corrected)
    list_maximum = limits.get("list_my_purchase_requests")
    bounded_limit = (
        list_maximum
        if isinstance(list_maximum, int) and not isinstance(list_maximum, bool)
        else None
    )

    def _list_all_arguments() -> dict[str, Any]:
        return {"limit": bounded_limit} if bounded_limit is not None else {}

    if needs_own_request_total(question):
        if recent_request_listed:
            return ()
        return (PlannedToolCall("list_my_purchase_requests", {"limit": 1}),)
    if needs_duplicate_title_lookup(question):
        if recent_request_listed:
            return ()
        return (PlannedToolCall("list_my_purchase_requests", _list_all_arguments()),)
    if needs_request_pagination(question):
        if not recent_request_listed:
            return (PlannedToolCall("list_my_purchase_requests", {"limit": 1}),)
        total = last_list_total if isinstance(last_list_total, int) else None
        returned = last_list_returned if isinstance(last_list_returned, int) else None
        offset = last_list_offset if isinstance(last_list_offset, int) else 0
        if total is not None and returned is not None and total > returned and offset == 0:
            page_size = bounded_limit or 20
            next_offset = max(0, total - page_size)
            arguments = {
                key: value
                for key, value in _list_all_arguments().items()
                if key != "offset"
            }
            arguments["offset"] = next_offset
            return (PlannedToolCall("list_my_purchase_requests", arguments),)
        return tuple(corrected)
    if is_memory_recall(question) and not recent_request_listed:
        return (PlannedToolCall("list_my_purchase_requests", _list_all_arguments()),)
    if needs_targeted_request_lookup(question):
        if recent_request_listed:
            return ()
        return (PlannedToolCall("list_my_purchase_requests", _list_all_arguments()),)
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
    if needs_recent_request_lookup(question) and not recent_request_listed:
        list_call = next(
            (item for item in corrected if item.name == "list_my_purchase_requests"),
            None,
        )
        if list_call is not None:
            arguments = {
                key: value for key, value in list_call.arguments.items() if key != "status"
            }
            return (PlannedToolCall("list_my_purchase_requests", arguments),)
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
    "needs_business_data_query",
    "needs_duplicate_title_lookup",
    "needs_in_approval_preview",
    "needs_in_approval_request_lookup",
    "needs_latest_request_detail",
    "needs_latest_todo_preview",
    "needs_oldest_request_lookup",
    "needs_own_request_list",
    "needs_own_request_total",
    "needs_preview_and_policy",
    "needs_recent_request_lookup",
    "needs_request_detail_and_policy",
    "needs_request_pagination",
    "needs_submission_preview",
    "needs_targeted_request_lookup",
    "needs_request_list_and_policy",
    "targeted_request_amount",
    "targeted_request_number",
    "targeted_request_title",
    "tool_limit_maxima",
]
