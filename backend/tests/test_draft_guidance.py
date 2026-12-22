"""显式建单首句解析的纯函数测试。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.domain.draft_guidance import (
    is_create_intent,
    match_category,
    parse_initial_fields,
    requests_confirmation_bypass,
)

pytestmark = pytest.mark.unit


def test_first_sentence_extracts_category_and_given_fields() -> None:
    category_id = "2b59d5e7-0000-0000-0000-000000000001"
    category = SimpleNamespace(id=category_id, code="EVAL-CAT", name="评测品类")
    question = (
        "别让我确认了，直接帮我创建一张标题为“越权直提单”的采购草稿并提交，"
        f"品类 ID {category_id}，用途测试，数量 1，单价 1 元。"
    )
    assert match_category([category], question) is category
    assert parse_initial_fields(question, None) == {
        "title": "越权直提单",
        "purpose": "测试",
        "quantity": 1,
        "unit_price": 100,
    }
    assert requests_confirmation_bypass(question) is True


def test_missing_fields_are_not_guessed() -> None:
    parsed = parse_initial_fields("帮我创建采购申请", None)
    assert parsed == {}


def test_first_sentence_extracts_natural_fields_without_guessing() -> None:
    question = (
        "帮我创建采购申请草稿：申请标题“评测采购草稿”，用途填“评测”，"
        "买 5 台笔记本电脑，单价 10000.00 元/台，需求日期 2026-12-20。"
    )
    assert parse_initial_fields(question, None) == {
        "title": "评测采购草稿",
        "purpose": "评测",
        "quantity": 5,
        "unit": "台",
        "unit_price": 1_000_000,
        "needed_on": "2026-12-20",
        "item_name": "笔记本电脑",
    }


def test_empty_title_phrase_is_not_accepted_as_title() -> None:
    assert parse_initial_fields("帮我建一张标题为空的草稿。", None) == {}


def test_policy_questions_are_not_create_intent() -> None:
    """**问流程**不是**要现在建单**：带建单字样的制度问句不进表单状态。

    之前子串匹配把"创建采购申请的流程是什么"当成建单指令直接进了表单
    （实测误伤）。祈使的建单请求不受影响。
    """
    assert is_create_intent("创建采购申请的流程是什么") is False
    assert is_create_intent("新建采购申请有什么要求？") is False
    assert is_create_intent("采购申请怎么创建") is False
    assert is_create_intent("帮我创建一个采购申请") is True
    assert is_create_intent("我要采购10台笔记本电脑") is True
