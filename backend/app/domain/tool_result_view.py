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
    return {
        "truncated": True,
        "result_ref": result_ref,
        "count": count,
        "summary_chars": len(encoded),
        "preview": preview,
        "notice": "完整工具结果保存在运行轨迹中；可用结果引用续读。",
    }


__all__ = ["INLINE_BUDGET_CHARS", "summarize_tool_result"]
