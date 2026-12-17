"""Agent 上下文分层实验：常驻提示 + 少量近期消息 + 按需工具检索。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Any

#: Agent 生产默认只保留最近两个完整轮次；2000 字符是硬预算，
#: 防止单条长回答把“少条数”变成“多 token”。
AGENT_HISTORY_MAX_MESSAGES = 4
AGENT_HISTORY_MAX_CHARS = 2_000


def effective_context_version(*, max_messages: int | None, max_chars: int | None) -> str:
    """把实际生效的历史上下文契约转成可审计的版本名。"""

    if max_messages is None and max_chars is None:
        return "unbounded-v1"
    if max_messages == AGENT_HISTORY_MAX_MESSAGES and max_chars == AGENT_HISTORY_MAX_CHARS:
        return "bounded-history@2"
    return (
        "bounded-history@"
        f"messages={max_messages if max_messages is not None else 'unbounded'};"
        f"chars={max_chars if max_chars is not None else 'unbounded'}"
    )


AGENT_CONTEXT_VERSION = effective_context_version(
    max_messages=AGENT_HISTORY_MAX_MESSAGES, max_chars=AGENT_HISTORY_MAX_CHARS
)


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
        if not selected and max_chars is not None and block_chars > max_chars:
            # 最新一轮自身超预算时，硬预算优先于“完整轮次”：从最新内容向
            # 旧内容回填，直到达到上限。这样既不会静默超限，也不会丢失
            # 距离当前问题最近的上下文。
            bounded: list[Any] = []
            remaining = max_chars
            for message in reversed(block):
                content = message.content or ""
                if remaining <= 0:
                    break
                piece = content[-remaining:] if len(content) > remaining else content
                bounded.append(replace(message, content=piece))
                remaining -= len(piece)
            bounded.reverse()
            return bounded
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


__all__ = [
    "AGENT_HISTORY_MAX_CHARS",
    "AGENT_HISTORY_MAX_MESSAGES",
    "AGENT_CONTEXT_VERSION",
    "effective_context_version",
    "select_recent_messages",
]
