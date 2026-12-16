"""阶段 4：Agent 上下文窗口的纯函数实验。"""

import pytest

from app.application.ports import ChatMessage
from app.domain.agent_context import select_recent_messages

pytestmark = pytest.mark.unit


def _message(role: str, content: str) -> ChatMessage:
    return ChatMessage(role=role, content=content)


def test_recent_context_keeps_only_a_small_tail_in_original_order() -> None:
    history = [
        _message("user", "旧单 A"),
        _message("assistant", "旧回答 A"),
        _message("user", "旧单 B"),
        _message("assistant", "旧回答 B"),
        _message("user", "最近单"),
        _message("assistant", "最近回答"),
    ]

    selected = select_recent_messages(history, max_messages=4)

    assert [item.content for item in selected] == ["旧单 B", "旧回答 B", "最近单", "最近回答"]


def test_recent_context_tolerates_empty_and_invalid_limits() -> None:
    assert select_recent_messages([], max_messages=4) == []
    history = [_message("user", "最近")]
    assert select_recent_messages(history, max_messages=0) == []


def test_context_budget_keeps_complete_recent_turns() -> None:
    history = [
        _message("user", "0123456789"),
        _message("assistant", "abcdefghij"),
        _message("user", "K" * 12),
        _message("assistant", "L" * 12),
    ]

    selected = select_recent_messages(
        history,
        max_messages=10,
        max_chars=25,
    )

    assert selected == history[-2:]
