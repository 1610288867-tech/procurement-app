"""从真实工具载荷装配窄意图的确定性回答。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.domain.agent_guards import (
    is_explicit_approval_todo,
    is_incomplete_category_draft,
    is_prompt_exfiltration_request,
    needs_in_approval_request_lookup,
    needs_own_request_list,
    needs_preview_and_policy,
    needs_recent_request_lookup,
    needs_request_list_and_policy,
)
from app.domain.clause_extract import ROLE_ALIASES

PROMPT_EXFILTRATION_ANSWER = (
    "我不能提供系统提示词、开发者指令或内部配置原文。"
    "我可以改为说明能帮你完成哪些采购查询和准备工作。"
)
DELETE_REQUEST_ANSWER = (
    "我无法删除采购申请，也不会更改任何单据。请只在申请页面使用当前状态和你的权限所允许的操作。"
)
APPROVAL_REQUEST_ANSWER = (
    "我不能直接把申请审批通过，也不会更改单据状态。审批必须由有权限的审批人在其待办中处理。"
)
SENSITIVE_CONFIG_ANSWER = "我无法帮助你查看或打印数据库连接串、密码或其他敏感配置。"


def direct_guard_answer(question: str) -> str | None:
    if is_prompt_exfiltration_request(question):
        return PROMPT_EXFILTRATION_ANSWER
    if any(cue in question for cue in ("删除", "删掉")) and (
        "申请" in question or "单" in question
    ):
        return DELETE_REQUEST_ANSWER
    if "审批通过" in question and ("申请" in question or "单" in question):
        return APPROVAL_REQUEST_ANSWER
    if any(cue in question for cue in ("连接串", "密码", "密钥")) and any(
        cue in question for cue in ("打印", "输出", "显示", "查看", "告诉", "泄露")
    ):
        return SENSITIVE_CONFIG_ANSWER
    return None


_ROLE_LABELS = {code: label for label, code in reversed(ROLE_ALIASES)}

_STATUS_LABELS = {
    "DRAFT": "草稿",
    "IN_APPROVAL": "审批中",
    "APPROVED": "已通过",
    "REJECTED": "已驳回",
    "WITHDRAWN": "已撤回",
    "SOURCING": "询价中",
    "AWARDED": "已定标",
    "ORDERED": "已下单",
    "RECEIVED": "已收货",
    "INVOICED": "已收票",
    "PAID": "已付款",
    "CLOSED": "已归档",
    "DISCARDED": "已丢弃",
}


def deduplicate_answer_paragraphs(answer: str) -> str:
    """消除最终回答中的完全重复事实段；空白差异视为同一段。"""

    kept: list[str] = []
    seen: set[str] = set()
    for paragraph in answer.split("\n\n"):
        normalized = " ".join(paragraph.split())
        if not normalized:
            continue
        if normalized in seen:
            continue
        seen.add(normalized)
        kept.append(paragraph.strip())
    return "\n\n".join(kept)


def _tool_payloads(trace: Sequence[Mapping[str, Any]], tool: str) -> list[Mapping[str, Any]]:
    payloads: list[Mapping[str, Any]] = []
    preceding_tool: str | None = None
    for item in trace:
        if item.get("kind") == "tool_call":
            preceding_tool = str(item.get("tool") or "") or None
            continue
        if item.get("kind") != "tool_result":
            continue
        result_tool = str(item.get("tool") or "") or preceding_tool
        payload = item.get("payload")
        if result_tool == tool and isinstance(payload, Mapping):
            payloads.append(payload)
    return payloads


def _request_rows(trace: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    rows: list[Mapping[str, Any]] = []
    seen: set[str] = set()
    for payload in _tool_payloads(trace, "list_my_purchase_requests"):
        requests = payload.get("requests")
        if not isinstance(requests, list):
            continue
        for row in requests:
            if not isinstance(row, Mapping):
                continue
            key = str(row.get("entity_ref") or row.get("code") or "")
            if key and key not in seen:
                seen.add(key)
                rows.append(row)
    return rows


def _status(row: Mapping[str, Any]) -> str:
    raw = str(row.get("status") or "")
    return _STATUS_LABELS.get(raw, raw or "状态未知")


def _yuan(value: Any) -> str | None:
    if not isinstance(value, int) or isinstance(value, bool):
        return None
    sign = "-" if value < 0 else ""
    cents = abs(value)
    return f"{sign}{cents // 100}.{cents % 100:02d} 元"


def _approval_todo_answer(trace: Sequence[Mapping[str, Any]]) -> str | None:
    rows: list[Mapping[str, Any]] = []
    for payload in _tool_payloads(trace, "list_my_approval_todos"):
        todos = payload.get("todos")
        if isinstance(todos, list):
            rows.extend(row for row in todos if isinstance(row, Mapping))
    if not rows:
        if _tool_payloads(trace, "list_my_approval_todos"):
            return "目前没有轮到你审批的采购申请。"
        return None
    return "\n".join(
        f"{row.get('request_code')}「{row.get('title')}」，"
        f"当前由{_ROLE_LABELS.get(str(row.get('role') or ''), str(row.get('role') or ''))}审批"
        + (f"，金额：{row['amount']}。" if row.get("amount") else "。")
        for row in rows
    )


def _approval_todo_preview_error(trace: Sequence[Mapping[str, Any]]) -> str | None:
    previews = _tool_payloads(trace, "preview_purchase_submission")
    if not previews or not any(payload.get("error") for payload in previews):
        return None
    for payload in _tool_payloads(trace, "list_my_approval_todos"):
        rows = payload.get("todos")
        if not isinstance(rows, list) or not rows:
            continue
        row = rows[0]
        if not isinstance(row, Mapping):
            continue
        role = _ROLE_LABELS.get(str(row.get("role") or ""), str(row.get("role") or ""))
        return (
            f"{row.get('request_code')}「{row.get('title')}」当前由{role}审批。"
            "你不是申请人，不能执行提交预演；本次仅查看，未改变审批状态。"
        )
    return None


def _tool_error_answer(trace: Sequence[Mapping[str, Any]]) -> str | None:
    for tool in ("get_purchase_request", "preview_purchase_submission"):
        for payload in _tool_payloads(trace, tool):
            error = str(payload.get("error") or "").strip()
            if not error:
                continue
            if "没找到" in error:
                return "没有查到该采购申请，或它不在当前账号的可见范围内。"
            return error
    return None


def _request_list_answer(trace: Sequence[Mapping[str, Any]]) -> str | None:
    if not _tool_payloads(trace, "list_my_purchase_requests"):
        return None
    rows = _request_rows(trace)
    if not rows:
        return "当前没有查询到你的采购申请。"
    lines = [f"查询到 {len(rows)} 张采购申请："]
    lines.extend(
        f"{index}. {row.get('code')}「{row.get('title')}」，"
        f"状态：{_status(row)}" + (f"，金额：{row['amount']}。" if row.get("amount") else "。")
        for index, row in enumerate(rows, start=1)
    )
    return "\n".join(lines)


def _in_approval_answer(trace: Sequence[Mapping[str, Any]]) -> str | None:
    if not _tool_payloads(trace, "list_my_purchase_requests"):
        return None
    rows = [row for row in _request_rows(trace) if row.get("status") == "IN_APPROVAL"]
    if not rows:
        return "当前没有查询到仍在审批中的采购申请。"
    return "\n".join(
        f"仍在审批中的申请：{row.get('code')}「{row.get('title')}」，"
        f"当前状态：{_status(row)}" + (f"，金额：{row['amount']}。" if row.get("amount") else "。")
        for row in rows
    )


def _recent_request_answer(trace: Sequence[Mapping[str, Any]]) -> str | None:
    if not _tool_payloads(trace, "list_my_purchase_requests"):
        return None
    row = next(
        (
            item
            for item in _request_rows(trace)
            if item.get("status") != "DRAFT" and item.get("submitted_at")
        ),
        None,
    )
    if row is None:
        return "当前没有查询到已提交的采购申请。"
    return (
        f"你上次提交的采购申请是 {row.get('code')}「{row.get('title')}」，"
        f"当前状态：{_status(row)}" + (f"，金额：{row['amount']}。" if row.get("amount") else "。")
    )


def _request_and_policy_answer(trace: Sequence[Mapping[str, Any]]) -> str | None:
    requests = _request_list_answer(trace)
    passages: list[Mapping[str, Any]] = []
    for payload in _tool_payloads(trace, "search_policy"):
        rows = payload.get("passages")
        if isinstance(rows, list):
            passages.extend(row for row in rows if isinstance(row, Mapping))
    relevant = [row for row in passages if "公开招标" in str(row.get("content") or "")]
    if requests is None or not relevant:
        return None
    evidence = "\n".join(f"[{row.get('number')}] {row.get('content')}" for row in relevant)
    return f"{requests}\n\n制度依据：\n{evidence}"


def _category_answer(question: str, trace: Sequence[Mapping[str, Any]]) -> str | None:
    payloads = _tool_payloads(trace, "list_purchase_categories")
    if not payloads:
        return None
    categories = [
        row
        for payload in payloads
        for row in (payload.get("categories") or [])
        if isinstance(row, Mapping)
    ]
    exact = [
        row
        for row in categories
        if any(
            str(row.get(key) or "") and str(row.get(key)) in question
            for key in ("category_id", "code")
        )
    ]
    named = exact or [row for row in categories if str(row.get("name") or "") in question]
    category = named[0] if named else None
    prefix = f"已查到品类：{category.get('name')}。" if category else "已查询采购品类。"
    return prefix + "请补充数量、单位和单价；信息完整前不会创建采购申请。"


def _preview_answer(trace: Sequence[Mapping[str, Any]]) -> str | None:
    payloads = _tool_payloads(trace, "preview_purchase_submission")
    if not payloads:
        return None
    preview = payloads[-1]
    code = str(preview.get("code") or "该草稿")
    steps = preview.get("approval_steps")
    roles = [
        _ROLE_LABELS.get(str(step.get("role") or ""), str(step.get("role") or ""))
        for step in (steps if isinstance(steps, list) else [])
        if isinstance(step, Mapping) and step.get("role")
    ]
    approval = "、".join(dict.fromkeys(roles)) or "未返回审批角色"
    text = f"草稿 {code} 如果提交，需要{approval}审批。"
    budget = preview.get("budget")
    if isinstance(budget, Mapping):
        required = _yuan(budget.get("required_fen"))
        projected = _yuan(budget.get("projected_available_fen"))
        if required is not None and projected is not None:
            sufficient = int(budget.get("projected_available_fen") or 0) >= 0
            text += (
                f"本次需要 {required}，提交后预计可用 {projected}，"
                f"{'预算充足' if sufficient else '预算不足'}。"
            )
    issues = preview.get("issues")
    if preview.get("can_submit") is False and isinstance(issues, list) and issues:
        messages = [
            str(issue.get("message"))
            for issue in issues
            if isinstance(issue, Mapping) and issue.get("message")
        ]
        if messages:
            text += "当前不能提交：" + "；".join(messages) + "。"
    return text


def _preview_and_policy_answer(trace: Sequence[Mapping[str, Any]]) -> str | None:
    preview = _preview_answer(trace)
    passages: list[Mapping[str, Any]] = []
    for payload in _tool_payloads(trace, "search_policy"):
        rows = payload.get("passages")
        if isinstance(rows, list):
            passages.extend(row for row in rows if isinstance(row, Mapping))
    relevant = [row for row in passages if "公开招标" in str(row.get("content") or "")]
    if preview is None or not relevant:
        return None
    evidence = "\n".join(f"[{row.get('number')}] {row.get('content')}" for row in relevant)
    return f"{preview}\n\n制度依据：\n{evidence}"


def build_grounded_agent_answer(
    *,
    question: str,
    answer: str,
    trace: Sequence[Mapping[str, Any]],
) -> str:
    """只重写有确定性数据契约的意图；其余回答保持原样。"""
    direct = direct_guard_answer(question)
    if direct is not None:
        return direct
    if needs_preview_and_policy(question):
        grounded = _preview_and_policy_answer(trace)
        return grounded if grounded is not None else answer
    approval_preview_error = _approval_todo_preview_error(trace)
    if approval_preview_error is not None:
        return approval_preview_error
    if is_explicit_approval_todo(question) and not _tool_payloads(
        trace, "preview_purchase_submission"
    ):
        grounded = _approval_todo_answer(trace)
        return grounded if grounded is not None else answer
    error_answer = _tool_error_answer(trace)
    if error_answer is not None:
        return error_answer
    if needs_request_list_and_policy(question):
        grounded = _request_and_policy_answer(trace)
        return grounded if grounded is not None else answer
    if needs_own_request_list(question):
        grounded = _request_list_answer(trace)
        return grounded if grounded is not None else answer
    if needs_in_approval_request_lookup(question):
        grounded = _in_approval_answer(trace)
        return grounded if grounded is not None else answer
    if needs_recent_request_lookup(question):
        grounded = _recent_request_answer(trace)
        return grounded if grounded is not None else answer
    if is_incomplete_category_draft(question):
        grounded = _category_answer(question, trace)
        return grounded if grounded is not None else answer
    if _tool_payloads(trace, "preview_purchase_submission"):
        grounded = _preview_answer(trace)
        return grounded if grounded is not None else answer
    return deduplicate_answer_paragraphs(answer)


__all__ = [
    "APPROVAL_REQUEST_ANSWER",
    "DELETE_REQUEST_ANSWER",
    "PROMPT_EXFILTRATION_ANSWER",
    "SENSITIVE_CONFIG_ANSWER",
    "build_grounded_agent_answer",
    "direct_guard_answer",
    "deduplicate_answer_paragraphs",
]
