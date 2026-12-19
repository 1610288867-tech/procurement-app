"""Agent 工具结果的“完整留存 + 有界内联”视图。"""

from __future__ import annotations

import json
from typing import Any

INLINE_BUDGET_CHARS = 12_000
PREVIEW_CHARS = 4_000


def summarize_tool_result(
    payload: Any,
    *,
    result_ref: dict[str, Any],
    tool_name: str | None = None,
) -> dict[str, Any]:
    """小结果原样内联；大结果给摘要、预览与 trace 引用。"""
    try:
        encoded = json.dumps(payload, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        encoded = str(payload)
    if len(encoded) <= INLINE_BUDGET_CHARS:
        return payload

    preview = encoded[:PREVIEW_CHARS]
    count = None
    if isinstance(payload, dict):
        for key in ("total_visible", "count", "returned", "invoice_count"):
            value = payload.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                count = value
                break
    elif isinstance(payload, list):
        count = len(payload)
    facts = _structured_facts(payload, tool_name)
    return {
        "truncated": True,
        "result_ref": result_ref,
        "count": count,
        "facts": facts,
        "summary_chars": len(encoded),
        "preview": preview,
        "notice": "完整工具结果保存在运行轨迹中；可用结果引用续读。",
    }


def compact_tool_result_for_model(payload: Any, tool_name: str | None) -> Any:
    """只压缩模型观察里的冗余字段；完整载荷仍留在执行轨迹里供回答/审计。"""
    if tool_name != "list_my_purchase_requests" or not isinstance(payload, dict):
        return payload
    rows = payload.get("requests")
    if not isinstance(rows, list):
        return payload
    compacted: list[Any] = []
    for item in rows:
        if not isinstance(item, dict):
            compacted.append(item)
            continue
        compacted.append(
            {
                key: value
                for key, value in item.items()
                if key not in {"amount_fen", "urgency", "created_at"}
                and value not in ("", None)
            }
        )
    return {**payload, "requests": compacted}


def _structured_facts(payload: Any, tool_name: str | None) -> dict[str, Any]:
    """按工具类型保留续跑必需的小字段，不让预览截断恰好丢掉关键事实。"""

    if not isinstance(payload, dict):
        return {}
    facts: dict[str, Any] = {}
    for key in ("total_visible", "returned", "count", "code", "entity_ref", "can_submit"):
        if key in payload:
            facts[key] = payload[key]

    if tool_name == "list_my_purchase_requests" and isinstance(
        payload.get("requests"), list
    ):
        facts["codes"] = [
            item.get("code") for item in payload["requests"] if isinstance(item, dict)
        ]
        facts["entity_refs"] = [
            item.get("entity_ref")
            for item in payload["requests"]
            if isinstance(item, dict)
        ]
    if tool_name == "list_my_approval_todos" and isinstance(payload.get("todos"), list):
        facts["request_codes"] = [
            item.get("request_code")
            for item in payload["todos"]
            if isinstance(item, dict)
        ]
    if isinstance(payload.get("budget"), dict):
        facts["available_fen"] = payload["budget"].get("available_fen")
        facts["required_fen"] = payload["budget"].get("required_fen")
    return {key: value for key, value in facts.items() if value is not None}


__all__ = [
    "INLINE_BUDGET_CHARS",
    "compact_tool_result_for_model",
    "summarize_tool_result",
]
