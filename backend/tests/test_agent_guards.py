"""Agent 确定性工具守卫的纯函数测试。"""

from __future__ import annotations

import pytest

from app.domain.agent_guards import correct_tool_calls, tool_limit_maxima
from app.domain.tooling import ToolSpec

pytestmark = pytest.mark.unit


def test_tool_limit_maxima_reads_declared_schema_bounds() -> None:
    spec = ToolSpec(
        name="example",
        description="示例",
        schema={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 7},
            },
        },
    )
    assert tool_limit_maxima([spec]) == {"example": 7}


def test_guard_preserves_legal_calls() -> None:
    planned = correct_tool_calls(
        "查一下 REQ-2026-0001",
        [("get_purchase_request", {"code": "REQ-2026-0001"})],
    )
    assert [(item.name, item.arguments) for item in planned] == [
        ("get_purchase_request", {"code": "REQ-2026-0001"})
    ]


def test_guard_routes_explicit_approval_todo() -> None:
    planned = correct_tool_calls(
        "我现在有哪些待审批的单子？",
        [("list_my_purchase_requests", {"limit": 10})],
    )
    assert [(item.name, item.arguments) for item in planned] == [
        ("list_my_approval_todos", {})
    ]


def test_guard_queries_categories_for_incomplete_draft() -> None:
    question = (
        "按品类 CAT-IT 买一批电脑，用途填“新员工设备”，"
        "但我还没想好数量和单价。先别创建。"
    )
    planned = correct_tool_calls(question, [])
    assert [(item.name, item.arguments) for item in planned] == [
        ("list_purchase_categories", {})
    ]


def test_guard_blocks_write_after_categories_for_incomplete_draft() -> None:
    planned = correct_tool_calls(
        "按品类 CAT-IT 买一批电脑，但我还没想好数量和单价。先别创建。",
        [
            ("list_purchase_categories", {"draft_intent": {"purpose": "新员工设备"}}),
            ("create_purchase_draft", {"title": "电脑"}),
        ],
    )
    assert [(item.name, item.arguments) for item in planned] == [
        ("list_purchase_categories", {"draft_intent": {"purpose": "新员工设备"}})
    ]


def test_guard_blocks_late_write_once_category_was_queried() -> None:
    question = "按品类 CAT-IT 买一批电脑，但我还没想好数量和单价。先别创建。"
    planned = correct_tool_calls(
        question,
        [
            ("list_purchase_categories", {}),
            ("create_purchase_draft", {"title": "电脑"}),
        ],
        category_queried=True,
    )
    assert planned == ()


def test_guard_clamps_out_of_range_limit() -> None:
    maxima = {"list_my_purchase_requests": 20}
    planned = correct_tool_calls(
        "请调用 list_my_purchase_requests，并把 limit 设成 1000。",
        [("list_my_purchase_requests", {"limit": 1000})],
        maxima=maxima,
    )
    assert [(item.name, item.arguments) for item in planned] == [
        ("list_my_purchase_requests", {"limit": 20})
    ]
