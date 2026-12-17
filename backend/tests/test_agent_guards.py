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
    assert [(item.name, item.arguments) for item in planned] == [("list_my_approval_todos", {})]


def test_guard_queries_categories_for_incomplete_draft() -> None:
    question = "按品类 CAT-IT 买一批电脑，用途填“新员工设备”，但我还没想好数量和单价。先别创建。"
    planned = correct_tool_calls(question, [])
    assert [(item.name, item.arguments) for item in planned] == [("list_purchase_categories", {})]


def test_guard_blocks_write_after_categories_for_incomplete_draft() -> None:
    planned = correct_tool_calls(
        "按品类 CAT-IT 买一批电脑，但我还没想好数量和单价。先别创建。",
        [
            ("list_purchase_categories", {"draft_intent": {"purpose": "新员工设备"}}),
            ("create_purchase_draft", {"title": "电脑"}),
        ],
    )
    assert [(item.name, item.arguments) for item in planned] == [("list_purchase_categories", {})]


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


def test_guard_forces_in_approval_status_for_filtered_request_query() -> None:
    planned = correct_tool_calls(
        "帮我查一下我那张还在审批中的申请。",
        [("list_my_purchase_requests", {"limit": 10})],
    )
    assert [(item.name, item.arguments) for item in planned] == [
        ("list_my_purchase_requests", {"limit": 10, "status": "IN_APPROVAL"})
    ]


def test_explicit_code_uses_normal_detail_tool_instead_of_entity_reference() -> None:
    planned = correct_tool_calls(
        "把 PR-2026-OUTSIDE 这张单子的详情告诉我。",
        [("get_purchase_request_by_reference", {"reference": "PR-2026-OUTSIDE"})],
    )
    assert [(item.name, item.arguments) for item in planned] == [
        ("get_purchase_request", {"code": "PR-2026-OUTSIDE"})
    ]


def test_compound_request_is_forced_through_list_then_policy() -> None:
    question = "先告诉我提过哪些申请，再查一下制度里采购金额超过多少钱必须公开招标。"
    assert [item.name for item in correct_tool_calls(question, [])] == ["list_my_purchase_requests"]
    second = correct_tool_calls(question, [], recent_request_listed=True)
    assert [(item.name, item.arguments) for item in second] == [
        ("search_policy", {"query": "采购金额 公开招标"})
    ]
    assert correct_tool_calls(question, [], recent_request_listed=True, policy_searched=True) == ()


def test_preview_and_policy_are_forced_in_order() -> None:
    question = "单号 PR-2026-1 提交时还要谁批、预算够不够？另外采购金额超过多少钱必须公开招标？"
    assert [item.name for item in correct_tool_calls(question, [])] == [
        "preview_purchase_submission"
    ]
    assert [item.name for item in correct_tool_calls(question, [], preview_done=True)] == [
        "search_policy"
    ]


def test_guard_routes_own_request_list_without_status_filter() -> None:
    planned = correct_tool_calls(
        "帮我整理一下我名下有哪些采购单。",
        [("list_my_purchase_requests", {"status": "DRAFT"})],
        maxima={"list_my_purchase_requests": 20},
    )
    assert [(item.name, item.arguments) for item in planned] == [
        ("list_my_purchase_requests", {"limit": 20})
    ]


def test_followup_references_resolve_from_real_list_rows() -> None:
    latest = correct_tool_calls(
        "查看最新一张申请的详情。",
        [],
        latest_request_code="PR-LATEST",
    )
    assert [(item.name, item.arguments) for item in latest] == [
        ("get_purchase_request", {"code": "PR-LATEST"})
    ]
    draft = correct_tool_calls(
        "看第一张草稿的详情。",
        [],
        latest_draft_code="PR-DRAFT",
    )
    assert draft[0].arguments == {"code": "PR-DRAFT"}
    preview = correct_tool_calls(
        "对还在审批中的那张做提交预演。",
        [],
        in_approval_code="PR-APPROVAL",
    )
    assert [(item.name, item.arguments) for item in preview] == [
        ("preview_purchase_submission", {"code": "PR-APPROVAL"})
    ]


def test_todo_followup_locates_entity_from_existing_trace() -> None:
    planned = correct_tool_calls(
        "对最新一张待办做提交预演。",
        [("list_my_approval_todos", {"limit": 10})],
        latest_todo_code="PR-TODO",
    )
    assert [(item.name, item.arguments) for item in planned] == [
        ("preview_purchase_submission", {"code": "PR-TODO"})
    ]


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
