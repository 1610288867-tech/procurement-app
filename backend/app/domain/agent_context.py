"""Agent 上下文分层实验：常驻提示 + 少量近期消息 + 按需工具检索。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any


def select_recent_messages(
    history: Sequence[Any] | None,
    *,
    max_messages: int,
) -> list[Any]:
    """保留最近 N 条原始顺序消息；旧历史必须通过明确单号/工具按需读取。"""

    if max_messages <= 0:
        return []
    return list((history or [])[-max_messages:])


__all__ = ["select_recent_messages"]
