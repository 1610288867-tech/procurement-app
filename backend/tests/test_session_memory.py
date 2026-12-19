"""会话长期记忆提示的纯函数测试。"""

from __future__ import annotations

import pytest

from app.domain.session_memory import (
    build_memory_note,
    direct_memory_answer,
    is_memory_recall,
    is_remember_store,
    remembered_fact_from_messages,
)

pytestmark = pytest.mark.unit


def test_remember_store_is_distinguished_from_recall() -> None:
    store = "先记住：我最关心的草稿标题是 AGENTEVAL-草稿A。只需要回复已记住，不要展开。"
    recall = "我最开始让你记住的那张草稿，标题和金额分别是什么？"
    assert is_remember_store(store) is True
    assert direct_memory_answer(store) == "已记住。"
    assert is_remember_store(recall) is False
    assert is_memory_recall(recall) is True


def test_memory_note_keeps_latest_remembered_facts() -> None:
    contents = [
        "先记住：旧记忆是旧内容。",
        "先记住：我最关心的草稿标题是 AGENTEVAL-草稿A。只需要回复已记住。",
        "今天天气不错。",
        "记一下：我的常用品类是办公用品。",
    ]
    fact = remembered_fact_from_messages(contents, limit=2)
    assert "办公用品" in fact and "草稿A" in fact and "旧记忆" not in fact
    note = build_memory_note(contents)
    assert "会话长期记忆" in note and "草稿A" in note
