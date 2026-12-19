"""多轮追问的检索 query 改写（阶段 8）—— 纯函数测试。

要钉住的是**边界**而不是“能改写”：
- 有上下文才改写；点名制度/业务数据/换话题时**不能**改；
- 只改检索 query，原问题由调用方原样保留（这一点由 coordinator 的集成测试覆盖）。
"""

from __future__ import annotations

import pytest

from app.domain.query_rewrite import (
    ConversationContext,
    focus_question,
    is_smalltalk,
    needs_compound_agent,
    rewrite_retrieval_query,
)

pytestmark = pytest.mark.unit


def _context(
    previous_question: str = "《采购管理办法》第二条的招标线是多少？",
    titles: tuple[str, ...] = ("采购管理办法",),
) -> ConversationContext:
    return ConversationContext(previous_question=previous_question, doc_titles=titles)


def test_greeting_and_capability_question_are_deterministic_smalltalk() -> None:
    assert is_smalltalk("你好，你能做什么？") is True
    assert is_smalltalk("您好") is True
    assert is_smalltalk("采购金额超过多少钱必须公开招标？") is False


def test_compound_business_and_policy_question_needs_agent() -> None:
    assert needs_compound_agent(
        "先告诉我提过哪些申请，再查一下制度里采购金额超过多少钱必须公开招标。"
    )
    assert not needs_compound_agent("采购金额超过多少钱必须公开招标？")


def test_no_context_returns_the_original_question() -> None:
    assert rewrite_retrieval_query("第三条呢？", None).query == "第三条呢？"


def test_explicit_title_is_never_rewritten() -> None:
    result = rewrite_retrieval_query(
        "《工程类采购管理细则》第三条要求什么？", _context()
    )
    assert result.query == "《工程类采购管理细则》第三条要求什么？"
    assert result.reason == "explicit_title"
    assert result.used_context is False


def test_clause_follow_up_uses_the_previous_document_title() -> None:
    result = rewrite_retrieval_query("那第三条呢？", _context())
    assert result.query == "《采购管理办法》第三条"
    assert result.reason == "clause_follow_up"
    assert result.used_context is True


def test_clause_follow_up_can_take_the_title_from_previous_sources() -> None:
    context = _context(
        previous_question="第二条的招标线是多少？",  # 上一轮问题里没写书名号
        titles=("合同会签管理办法",),
    )
    result = rewrite_retrieval_query("第二条对财务会签的要求是什么？", context)
    assert result.query == "《合同会签管理办法》第二条对财务会签的要求是什么"


def test_condition_follow_up_keeps_the_condition_and_adds_the_title() -> None:
    context = _context(
        previous_question="合同金额超过五十万元要谁会签？",
        titles=("合同会签管理办法",),
    )
    result = rewrite_retrieval_query("那超过二百万元呢？", context)
    assert result.query == "《合同会签管理办法》超过二百万元"
    assert result.reason == "condition_follow_up"


def test_business_data_follow_up_is_left_to_the_agent() -> None:
    """“那第 2 张单子呢”不是制度问题；硬塞制度标题会把检索带偏。"""
    result = rewrite_retrieval_query("那第2张单子呢？", _context())
    assert result.query == "那第2张单子呢？"
    assert result.reason == "business_data"
    assert result.used_context is False


def test_topic_switch_is_not_rewritten_into_the_previous_policy() -> None:
    result = rewrite_retrieval_query("那差旅费呢？", _context())
    assert result.query == "那差旅费呢？"
    assert result.reason == "topic_switch"


def test_pronoun_follow_up_uses_the_previous_question() -> None:
    result = rewrite_retrieval_query(
        "那它需要谁审批？",
        _context(previous_question="工程类采购六十万元需要公开招标吗？"),
    )
    assert result.query == "工程类采购六十万元需要公开招标吗？ 它需要谁审批"
    assert result.reason == "pronoun_follow_up"


def test_no_previous_question_or_sources_is_not_enough_context() -> None:
    assert rewrite_retrieval_query("第三条呢？", None).reason == "no_context"
    assert rewrite_retrieval_query("第三条呢？", _context(titles=())).reason == (
        "no_context"
    )


def test_rewrite_is_deterministic_and_length_capped() -> None:
    long_previous = "《采购管理办法》" + "很长的上一轮问题" * 80
    context = _context(previous_question=long_previous)
    first = rewrite_retrieval_query("那它呢？", context)
    second = rewrite_retrieval_query("那它呢？", context)
    assert first == second
    assert len(first.query) <= 500


def test_empty_question_is_returned_unchanged() -> None:
    assert rewrite_retrieval_query("   ", _context()).reason == "empty"


def test_focus_question_extracts_tail_after_long_background() -> None:
    long_question = "无关背景。" * 40 + "问题：我名下标题含“草稿A”的采购申请金额是多少元？"
    assert "草稿A" in focus_question(long_question)
    assert "无关背景" not in focus_question(long_question)


def test_focus_question_keeps_short_question_unchanged() -> None:
    question = "制度里采购金额超过多少钱必须公开招标？"
    assert focus_question(question) == question
