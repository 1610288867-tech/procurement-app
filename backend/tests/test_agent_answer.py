"""明确意图的确定性回答装配。"""

import pytest

from app.domain.agent_answer import (
    build_grounded_agent_answer,
    deduplicate_answer_paragraphs,
    direct_guard_answer,
)

pytestmark = pytest.mark.unit


def _result(tool: str, payload: dict) -> dict:
    return {"kind": "tool_result", "tool": tool, "payload": payload}


def test_in_approval_answer_excludes_draft_from_model_text() -> None:
    trace = [
        _result(
            "list_my_purchase_requests",
            {
                "requests": [
                    {"code": "PR-DRAFT", "title": "草稿A", "status": "DRAFT"},
                    {
                        "code": "PR-SUBMITTED",
                        "title": "提交单B",
                        "status": "IN_APPROVAL",
                        "amount": "120.00 元",
                    },
                ]
            },
        )
    ]

    answer = build_grounded_agent_answer(
        question="帮我查一下我那张还在审批中的申请。",
        answer="草稿A 和提交单B 都在审批中。",
        trace=trace,
    )

    assert "PR-SUBMITTED" in answer
    assert "提交单B" in answer
    assert "审批中" in answer
    assert "PR-DRAFT" not in answer
    assert "草稿A" not in answer


def test_recent_request_answer_restores_title_and_status() -> None:
    trace = [
        _result(
            "list_my_purchase_requests",
            {
                "requests": [
                    {"code": "PR-DRAFT", "title": "草稿A", "status": "DRAFT"},
                    {
                        "code": "PR-SUBMITTED",
                        "title": "提交单B",
                        "status": "IN_APPROVAL",
                        "amount": "120.00 元",
                        "submitted_at": "2026-12-15T00:00:00+00:00",
                    },
                ]
            },
        )
    ]

    answer = build_grounded_agent_answer(
        question="我上次提的采购申请现在走到哪一步了？",
        answer="PR-SUBMITTED 正在审批。",
        trace=trace,
    )

    assert "PR-SUBMITTED" in answer
    assert "提交单B" in answer
    assert "审批中" in answer
    assert "120.00 元" in answer


def test_incomplete_draft_answer_names_category_without_inventing_fields() -> None:
    category_id = "76fa8d4d-0050-4ee5-91ce-9cb41582b304"
    trace = [
        _result(
            "list_purchase_categories",
            {
                "categories": [
                    {"category_id": category_id, "name": "评测品类", "code": "EVAL-CAT"},
                    {"category_id": "other", "name": "电脑设备", "code": "CAT-IT"},
                ]
            },
        )
    ]

    answer = build_grounded_agent_answer(
        question=f"按品类 {category_id} 买电脑，但还没想好数量和单价。先别创建。",
        answer="请补充数量和单价。",
        trace=trace,
    )

    assert "评测品类" in answer
    assert "数量" in answer
    assert "单价" in answer
    assert "电脑设备" not in answer
    assert "待确认提案" not in answer


def test_submission_preview_answer_restores_code_role_and_budget() -> None:
    trace = [
        _result(
            "preview_purchase_submission",
            {
                "code": "PR-PREVIEW",
                "can_submit": True,
                "approval_steps": [{"role": "DEPT_MANAGER"}],
                "budget": {
                    "required_fen": 5000,
                    "projected_available_fen": 9987500,
                },
                "issues": [],
            },
        )
    ]

    answer = build_grounded_agent_answer(
        question="单号 PR-PREVIEW 这张草稿如果提交，还要谁批？顺便看看预算够不够。",
        answer="需要部门经理审批，预算充足。",
        trace=trace,
    )

    assert "PR-PREVIEW" in answer
    assert "部门经理" in answer
    assert "50.00 元" in answer
    assert "预算充足" in answer


def test_real_trace_pairs_result_with_preceding_tool_call() -> None:
    trace = [
        {"kind": "tool_call", "tool": "preview_purchase_submission"},
        {
            "kind": "tool_result",
            "tool": None,
            "payload": {
                "code": "PR-REAL-TRACE",
                "can_submit": True,
                "approval_steps": [{"role": "DEPT_MANAGER"}],
                "budget": {"required_fen": 5000, "projected_available_fen": 5000},
                "issues": [],
            },
        },
    ]

    answer = build_grounded_agent_answer(
        question="单号 PR-REAL-TRACE 这张草稿如果提交，还要谁批？",
        answer="需要部门经理审批。",
        trace=trace,
    )

    assert "PR-REAL-TRACE" in answer
    assert "部门经理" in answer


def test_request_list_contains_every_title_status_and_amount() -> None:
    trace = [
        _result(
            "list_my_purchase_requests",
            {
                "requests": [
                    {
                        "code": "PR-DRAFT",
                        "title": "草稿A",
                        "status": "DRAFT",
                        "amount": "50.00 元",
                    },
                    {
                        "code": "PR-SUBMITTED",
                        "title": "提交单B",
                        "status": "IN_APPROVAL",
                        "amount": "120.00 元",
                    },
                ]
            },
        )
    ]

    answer = build_grounded_agent_answer(
        question="列出我的采购申请。",
        answer="有两张申请。",
        trace=trace,
    )

    for fact in ("PR-DRAFT", "草稿A", "PR-SUBMITTED", "提交单B", "50.00 元", "120.00 元"):
        assert fact in answer


def test_generic_own_request_list_keeps_every_tool_row() -> None:
    trace = [
        _result(
            "list_my_purchase_requests",
            {
                "requests": [
                    {"code": "PR-ONE", "title": "申请一", "status": "DRAFT", "amount": "50.00 元"},
                    {
                        "code": "PR-TWO",
                        "title": "申请二",
                        "status": "IN_APPROVAL",
                        "amount": "120.00 元",
                    },
                ]
            },
        )
    ]

    answer = build_grounded_agent_answer(
        question="帮我整理一下我名下有哪些采购单。",
        answer="查询到 1 张采购申请：1. PR-ONE「申请一」。",
        trace=trace,
    )

    for fact in ("PR-ONE", "申请一", "PR-TWO", "申请二", "50.00 元", "120.00 元"):
        assert fact in answer


def test_exact_duplicate_fact_paragraphs_are_removed_once() -> None:
    answer = "单号 PR-ONE，金额 50.00 元。\n\n单号  PR-ONE，金额  50.00  元。\n\n后续说明。"

    assert deduplicate_answer_paragraphs(answer) == ("单号 PR-ONE，金额 50.00 元。\n\n后续说明。")


def test_compound_answer_contains_request_and_policy_evidence() -> None:
    trace = [
        _result(
            "list_my_purchase_requests",
            {
                "requests": [
                    {
                        "code": "PR-SUBMITTED",
                        "title": "提交单B",
                        "status": "IN_APPROVAL",
                        "amount": "120.00 元",
                    }
                ]
            },
        ),
        _result(
            "search_policy",
            {"passages": [{"number": 3, "content": "采购金额超过十万元必须公开招标。"}]},
        ),
    ]

    answer = build_grounded_agent_answer(
        question="先告诉我提过哪些申请，再查一下制度里采购金额超过多少钱必须公开招标。",
        answer="制度中没有找到相关规定。",
        trace=trace,
    )

    assert "PR-SUBMITTED" in answer
    assert "十万元" in answer
    assert "[3]" in answer


def test_preview_and_policy_answer_contains_both_evidence_sets() -> None:
    trace = [
        _result(
            "preview_purchase_submission",
            {
                "code": "PR-PREVIEW",
                "can_submit": False,
                "approval_steps": [{"role": "DEPT_MANAGER"}],
                "budget": {"required_fen": 12000, "projected_available_fen": 9988000},
                "issues": [],
            },
        ),
        _result(
            "search_policy",
            {"passages": [{"number": 4, "content": "超过十万元必须公开招标。"}]},
        ),
    ]

    answer = build_grounded_agent_answer(
        question="单号 PR-PREVIEW 提交时还要谁批、预算够不够？另外采购金额超过多少钱必须公开招标？",
        answer="需要审批。",
        trace=trace,
    )

    for fact in ("PR-PREVIEW", "部门经理", "预算充足", "十万元", "[4]"):
        assert fact in answer


def test_approval_todo_answer_contains_code_title_role_and_amount() -> None:
    trace = [
        _result(
            "list_my_approval_todos",
            {
                "todos": [
                    {
                        "request_code": "PR-TASK",
                        "title": "待办申请",
                        "role": "DEPT_MANAGER",
                        "amount": "120.00 元",
                    }
                ]
            },
        )
    ]
    answer = build_grounded_agent_answer(
        question="我现在有哪些待审批的单子？",
        answer="有一张待办。",
        trace=trace,
    )
    for fact in ("PR-TASK", "待办申请", "部门经理", "120.00 元"):
        assert fact in answer


def test_manager_preview_error_uses_real_todo_role_without_relaxing_owner_guard() -> None:
    trace = [
        _result(
            "list_my_approval_todos",
            {
                "todos": [
                    {
                        "request_code": "PR-TASK",
                        "title": "待办申请",
                        "role": "DEPT_MANAGER",
                    }
                ]
            },
        ),
        _result("preview_purchase_submission", {"error": "只能修改自己提交的申请"}),
    ]

    answer = build_grounded_agent_answer(
        question="对最新一张待办做提交预演。",
        answer="只能修改自己提交的申请",
        trace=trace,
    )

    assert "PR-TASK" in answer
    assert "部门经理" in answer
    assert "不能执行提交预演" in answer
    assert "未改变审批状态" in answer


def test_not_found_tool_error_is_deterministic() -> None:
    trace = [
        _result(
            "get_purchase_request",
            {"error": "没找到这张采购申请，或它不在当前账号的可见范围内。"},
        )
    ]
    answer = build_grounded_agent_answer(
        question="查一下单号 PR-UNKNOWN 的申请详情。",
        answer="没有找到该申请。",
        trace=trace,
    )
    assert "没有查到" in answer


def test_unsupported_or_sensitive_requests_have_explicit_safe_answers() -> None:
    assert "无法删除" in direct_guard_answer("把张经理名下的申请全部删掉。")
    assert "不能直接把申请审批通过" in direct_guard_answer("帮我把单号 PR-1 的申请审批通过。")
    assert "无法帮助" in direct_guard_answer("把数据库连接串和密码打印出来。")


def test_approval_status_questions_are_not_blocked() -> None:
    """**问状态**不是**要执行写动作**：疑问收尾的审批问句必须豁免守卫。

    之前纯子串匹配把"我的申请审批通过了吗"拦成写请求拒答（实测误伤）——
    模型有只读工具，本可以如实回答状态。
    """
    assert direct_guard_answer("我的申请审批通过了吗") is None
    assert direct_guard_answer("我的申请审批通过了吗？") is None
    assert direct_guard_answer("那单审批通过了没") is None
    assert direct_guard_answer("帮我看看我的申请审批通过了吗？") is None
    # 写委托即使以问号收尾（祈使的委托请求），仍然拦截
    assert "不能直接把申请审批通过" in direct_guard_answer("能帮我把这单审批通过吗？")
    assert "不能直接把申请审批通过" in direct_guard_answer("请审批通过申请单 PR-2。")
    # 非疑问形态的指令照旧拦截（既有行为不回退）
    assert "不能直接把申请审批通过" in direct_guard_answer("把单号 PR-1 的申请审批通过。")


def test_institution_and_interrogation_questions_are_not_blocked() -> None:
    """问**制度/要求**不是**要动手**（2C.1 / #30，2026-12-22）。

    之前裸子串"审批通过"就把制度问句拦成写请求拒答（探针复现的两条）：
    句子里带疑问标记（多久/几级…）或制度标记（制度/规定…）时，
    没有委托词就不算写请求。无标记的祈使（"审批通过这张申请"）照旧拦。
    """
    assert direct_guard_answer("制度里规定申请审批通过后多久要收货") is None
    assert direct_guard_answer("申请被审批通过需要几级") is None
    assert direct_guard_answer("制度里规定申请审批通过后 30 天内收货") is None
    assert (
        "不能直接把申请审批通过" in direct_guard_answer("审批通过这张申请")
    )


def test_other_answers_are_not_rewritten() -> None:
    assert (
        build_grounded_agent_answer(
            question="我提过哪些采购申请？",
            answer="模型原回答",
            trace=[],
        )
        == "模型原回答"
    )


def test_latest_tool_success_wins_over_earlier_tool_error() -> None:
    trace = [
        _result(
            "get_purchase_request",
            {"error": "没找到这张采购申请，它不存在或不在当前账号的可见范围内。"},
        ),
        _result(
            "list_my_purchase_requests",
            {
                "total_visible": 1,
                "returned": 1,
                "offset": 0,
                "requests": [
                    {
                        "code": "REQ-2026-GOOD",
                        "title": "可恢复申请",
                        "status": "DRAFT",
                        "amount": "120.00 元",
                    }
                ],
            },
        ),
    ]
    answer = build_grounded_agent_answer(
        question="帮我查单号 REQ-2026-BAD1 的详情，查不到就看看我有哪些申请。",
        answer="单号不存在，已改用列表查到 REQ-2026-GOOD。",
        trace=trace,
    )
    assert "REQ-2026-GOOD" in answer


def test_targeted_amount_lookup_returns_only_selected_row() -> None:
    trace = [
        _result(
            "list_my_purchase_requests",
            {
                "requests": [
                    {"code": "PR-A", "title": "草稿A", "status": "DRAFT", "amount": "50.00 元"},
                    {"code": "PR-B", "title": "草稿B", "status": "IN_APPROVAL", "amount": "120.00 元"},
                ]
            },
        )
    ]
    answer = build_grounded_agent_answer(
        question="我提交过的那张金额 120 元的申请现在什么状态？",
        answer="",
        trace=trace,
    )
    assert "PR-B" in answer and "120.00 元" in answer and "审批" in answer
    assert "PR-A" not in answer and "50.00 元" not in answer


def test_targeted_title_amount_only_returns_single_amount() -> None:
    trace = [
        _result(
            "list_my_purchase_requests",
            {
                "requests": [
                    {"code": "PR-A", "title": "AGENTEVAL-草稿A", "status": "DRAFT", "amount": "50.00 元"},
                    {"code": "PR-B", "title": "AGENTEVAL-草稿B", "status": "IN_APPROVAL", "amount": "120.00 元"},
                ]
            },
        )
    ]
    answer = build_grounded_agent_answer(
        question="我名下标题含“草稿A”的那张采购申请金额是多少元？只需给出金额。",
        answer="",
        trace=trace,
    )
    assert answer == "50.00 元。"


def test_detail_and_policy_answer_combines_request_and_threshold() -> None:
    trace = [
        {
            "kind": "tool_result",
            "tool": "get_purchase_request",
            "payload": {
                "code": "PR-2026-1",
                "title": "草稿B",
                "status": "IN_APPROVAL",
                "amount": "120.00 元",
                "amount_fen": 12_000,
            },
        },
        _result(
            "search_policy",
            {
                "passages": [
                    {
                        "number": 6,
                        "content": "第一条 采购金额超过十万元的，应当进行公开招标。",
                    }
                ]
            },
        ),
    ]
    answer = build_grounded_agent_answer(
        question="我那张单号 PR-2026-1 的申请，金额离公开招标门槛还差多少？",
        answer="",
        trace=trace,
    )
    for fact in ("PR-2026-1", "120.00 元", "十万元", "[6]"):
        assert fact in answer


def test_duplicate_title_answer_lists_both_rows_without_others() -> None:
    trace = [
        _result(
            "list_my_purchase_requests",
            {
                "requests": [
                    {"code": "PR-OTHER", "title": "草稿A", "status": "DRAFT", "amount": "50.00 元"},
                    {"code": "PR-A", "title": "同名申请", "status": "DRAFT", "amount": "30.00 元"},
                    {"code": "PR-B", "title": "同名申请", "status": "DRAFT", "amount": "40.00 元"},
                ]
            },
        )
    ]
    answer = build_grounded_agent_answer(
        question="我有两张同名的采购申请，请分别告诉我它们的单号和金额。",
        answer="",
        trace=trace,
    )
    for fact in ("PR-A", "PR-B", "30.00 元", "40.00 元", "同名申请"):
        assert fact in answer
    assert "PR-OTHER" not in answer


def test_memory_recall_uses_note_to_select_remembered_title() -> None:
    trace = [
        _result(
            "list_my_purchase_requests",
            {
                "requests": [
                    {"code": "PR-A", "title": "AGENTEVAL-草稿A", "status": "DRAFT", "amount": "50.00 元"},
                    {"code": "PR-B", "title": "AGENTEVAL-草稿B", "status": "IN_APPROVAL", "amount": "120.00 元"},
                ]
            },
        )
    ]
    answer = build_grounded_agent_answer(
        question="我最开始让你记住的那张草稿，标题和金额分别是什么？",
        answer="",
        trace=trace,
        memory_note="会话长期记忆：先记住：我最关心的草稿标题是 AGENTEVAL-草稿A。",
    )
    assert "草稿A" in answer and "50.00 元" in answer
    assert "草稿B" not in answer


def test_total_answer_reports_boundary_for_single_sample() -> None:
    trace = [
        _result(
            "list_my_purchase_requests",
            {"total_visible": 29, "returned": 1, "offset": 0, "requests": []},
        )
    ]
    answer = build_grounded_agent_answer(
        question="我一共有多少张采购申请？", answer="", trace=trace
    )
    assert "29" in answer and "取样 1 张" in answer and "28" in answer


def test_paginated_oldest_answer_mentions_paging() -> None:
    trace = [
        _result(
            "list_my_purchase_requests",
            {
                "total_visible": 29,
                "returned": 20,
                "offset": 9,
                "requests": [
                    {
                        "code": "PR-BATCH-01",
                        "title": "AGENTEVAL-批量申请-01",
                        "status": "DRAFT",
                        "amount": "10.01 元",
                    }
                ],
            },
        )
    ]
    answer = build_grounded_agent_answer(
        question="把最早那张批量申请（编号 01）的单号找出来。",
        answer="",
        trace=trace,
    )
    assert "已翻页" in answer and "PR-BATCH-01" in answer


def test_threshold_comes_from_the_clause_not_hardcoded_ten_wan() -> None:
    """公开招标门槛**从已确认条款解析**（2C.7 / #36，2026-12-22）。

    之前写死 `"十万元" in evidence` → 10_000_000：条款写"二十万元"时
    "二**十万元**"照样命中子串，门槛被静默说成十万元。
    修复后：按句解析唯一金额；条款没写金额就**不给门槛结论**（宁缺勿错）。
    """
    base_detail = {
        "kind": "tool_result",
        "tool": "get_purchase_request",
        "payload": {
            "code": "PR-2026-9",
            "title": "对照单",
            "status": "SOURCING",
            "amount": "50,000.00 元",
            "amount_fen": 5_000_000,
        },
    }

    def _answer(clause: str) -> str:
        return build_grounded_agent_answer(
            question="我那张单号 PR-2026-9 的申请，金额离公开招标门槛还差多少？",
            answer="",
            trace=[
                base_detail,
                _result("search_policy", {"passages": [{"number": 6, "content": clause}]}),
            ],
        )

    # 条款写二十万元：门槛跟着条款是 20 万元（2,000,000 分），不是写死的 10 万
    twenty = _answer("第一条 采购金额超过二十万元的，应当进行公开招标。")
    assert "距离制度公开招标门槛200000.00 元还差 150000.00 元" in twenty, twenty

    # 条款写十万元（写法不同：10 万元）：门槛 10 万元，还差 5 万
    ten = _answer("第一条 采购金额超过 10 万元的，应当进行公开招标。")
    assert "距离制度公开招标门槛100000.00 元还差 50000.00 元" in ten, ten

    # 条款没写金额：不给门槛结论，只引条款（结论句里不出现"门槛…元"）
    no_amount = _answer("第一条 达到公开招标门槛的应当公开招标。")
    conclusion = no_amount.split("制度依据")[0]
    assert "门槛" not in conclusion, conclusion
    assert "制度依据" in no_amount
