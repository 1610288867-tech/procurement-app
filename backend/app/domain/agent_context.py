"""Agent 上下文分层实验：常驻提示 + 少量近期消息 + 按需工具检索。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any


def select_recent_messages(
    history: Sequence[Any] | None,
    *,
    max_messages: int,
    max_chars: int | None = None,
) -> list[Any]:
    """保留最近完整轮次，并施加内容字符预算；旧历史必须按需读取。

    `max_chars` 只用于本地裁剪，不是供应商 token 上限。
    """

    if max_messages <= 0:
        return []
    messages = list(history or [])
    selected: list[Any] = []
    used_chars = 0
    end = len(messages)
    while end > 0 and len(selected) < max_messages:
        start = end - 1
        if messages[start].role == "assistant" and (
            start > 0 and messages[start - 1].role == "user"
        ):
            start -= 1
        block = messages[start:end]
        block_chars = sum(len(message.content or "") for message in block)
        if selected and (
            len(selected) + len(block) > max_messages
            or max_chars is not None
            and used_chars + block_chars > max_chars
        ):
            break
        selected = block + selected
        used_chars += block_chars
        end = start
    return selected


__all__ = ["select_recent_messages"]
