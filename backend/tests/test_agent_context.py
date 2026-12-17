"""阶段 4：Agent 上下文窗口的纯函数实验。"""

import pytest

from app.application.coordinators.knowledge.sessions import SessionsOpsMixin
from app.application.ports import ChatMessage
from app.domain.agent_context import (
    AGENT_CONTEXT_VERSION,
    effective_context_version,
    select_recent_messages,
)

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


def test_context_budget_bounds_even_when_latest_turn_is_over_budget() -> None:
    """硬预算必须约束最新一轮本身，不能因为“不能空”而静默超限。"""

    latest_user = "u" * 18
    latest_assistant = "a" * 18
    history = [
        _message("user", "old"),
        _message("assistant", "old answer"),
        _message("user", latest_user),
        _message("assistant", latest_assistant),
    ]

    selected = select_recent_messages(history, max_messages=4, max_chars=20)

    assert selected
    assert len(selected) <= 4
    assert sum(len(message.content or "") for message in selected) <= 20
    assert [message.role for message in selected] == ["user", "assistant"]
    assert selected[0].content == latest_user[-2:]
    assert selected[-1].content == latest_assistant


def test_bounded_context_has_an_evidence_version() -> None:
    """上下文口径变化必须进入评测证据，不能继续沿用 unbounded 版本名。"""

    assert AGENT_CONTEXT_VERSION == "bounded-history@2"
    assert AGENT_CONTEXT_VERSION != "unbounded-v1"


def test_context_version_reflects_effective_limits() -> None:
    assert effective_context_version(max_messages=None, max_chars=None) == "unbounded-v1"
    assert effective_context_version(max_messages=4, max_chars=2_000) == AGENT_CONTEXT_VERSION
    custom = effective_context_version(max_messages=6, max_chars=1_200)
    assert custom == "bounded-history@messages=6;chars=1200"


async def test_recent_history_read_matches_model_context_bound() -> None:
    """数据库读取上限不应大于 Agent 实际保留的历史上限。"""

    captured: dict[str, int] = {}

    class Repo:
        async def recent_messages(self, session_id: object, *, limit: int):
            captured["limit"] = limit
            return []

    coordinator = object.__new__(SessionsOpsMixin)
    coordinator._knowledge = Repo()  # type: ignore[attr-defined]

    assert await coordinator._recent_history(session_id=object()) == []
    assert captured["limit"] == 4
