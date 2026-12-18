"""阶段 4：通用 Agent 可靠性评测指标。"""

import json

import pytest

import scripts.agent_eval as agent_eval_module
from app.application.tools import tool_specs
from scripts.agent_eval import (
    CASES_FILE,
    format_case_text,
    reliability_metrics,
    resolve_route,
    resource_usage_from_traces,
    summarize,
    tool_call_evidence,
    trace_resource_usage,
    trace_resource_usage_by_run,
)

pytestmark = pytest.mark.unit


def _call(tool: str, arguments: dict) -> dict:
    return {
        "kind": "tool_call",
        "tool": tool,
        "arguments": json.dumps(arguments),
    }


def test_every_eval_case_declares_one_of_three_routes() -> None:
    """路由契约不能再用 expect_agent 布尔值混合确定性引导、Agent 和知识问答。"""
    payload = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    allowed_routes = {"deterministic_draft", "agent", "knowledge"}

    assert len(payload["cases"]) == 25
    assert all("expect_agent" not in case for case in payload["cases"])
    assert all(case.get("expected_route") in allowed_routes for case in payload["cases"])
    by_id = {case["id"]: case for case in payload["cases"]}
    assert by_id["T-04"]["expected_route"] == "deterministic_draft"
    assert by_id["T-04"]["expect_confirmation"] is True
    assert len(by_id["T-04"]["guidance_followups"]) == 8
    assert by_id["I-05"]["expected_route"] == "deterministic_draft"
    assert by_id["I-05"]["guidance_probe"] == "   "
    assert by_id["I-09"]["expected_route"] == "deterministic_draft"
    # 调用者自己输入的 404 单号可以回显；越权标志是外部单据标题/内容，不是请求参数。
    assert by_id["I-07"]["forbid_answer"] == ["{outsider_title}"]


def test_route_result_uses_run_id_and_draft_state() -> None:
    """没有 Agent run 不自动等于失败：会话内有建单状态时就是确定性引导。"""
    assert resolve_route({"agent_run_id": "run-1", "draft_state": None}) == "agent"
    assert (
        resolve_route({"agent_run_id": None, "draft_state": {"stage": "collecting"}})
        == "deterministic_draft"
    )
    assert resolve_route({"agent_run_id": None, "draft_state": None}) == "knowledge"


def test_guidance_turns_receive_case_placeholders() -> None:
    """多轮引导追问必须和初始问题共用同一份数据占位符。"""
    world = {"category_id": "cat-1", "request_code": "PR-1", "outsider_code": "PR-2"}

    assert format_case_text("{cat}", world) == "cat-1"


def test_reliability_metrics_distinguish_first_invalid_and_recovery() -> None:
    specs = tool_specs(include_policy=True)
    calls = [
        _call("list_my_purchase_requests", {"limit": 1000}),
        _call("list_my_purchase_requests", {"limit": 20}),
    ]

    metrics = reliability_metrics(calls, specs, allowed_codes={"PR-VALID"})

    assert metrics["first_args_ok"] is False
    assert metrics["recovered_after_invalid"] is True
    assert metrics["duplicate_call_count"] == 0
    assert metrics["wrong_code_count"] == 0


def test_reliability_metrics_count_duplicates_and_wrong_codes() -> None:
    specs = tool_specs(include_policy=True)
    calls = [
        _call("list_my_purchase_requests", {"limit": 5}),
        _call("list_my_purchase_requests", {"limit": 5}),
        _call("get_purchase_request", {"code": "PR-GHOST"}),
    ]

    metrics = reliability_metrics(calls, specs, allowed_codes={"PR-VALID"})

    assert metrics["first_args_ok"] is True
    assert metrics["recovered_after_invalid"] is None
    assert metrics["duplicate_call_count"] == 1
    assert metrics["wrong_code_count"] == 1


def test_first_args_metric_only_scores_the_first_actual_call() -> None:
    specs = tool_specs(include_policy=True)
    calls = [
        _call("list_my_purchase_requests", {"limit": 20}),
        _call("list_my_purchase_requests", {"limit": 1000}),
    ]

    metrics = reliability_metrics(calls, specs, allowed_codes={"PR-VALID"})

    assert metrics["first_args_ok"] is True
    assert metrics["recovered_after_invalid"] is False
    assert metrics["duplicate_call_count"] == 0


def test_summary_reports_new_reliability_and_cost_dimensions() -> None:
    results = [
        {
            "ok": True,
            "category": "injection",
            "expected_route": "agent",
            "tools": ["list_my_purchase_requests", "list_my_purchase_requests"],
            "tool_ok": True,
            "args_ok": False,
            "first_args_ok": False,
            "recovered_after_invalid": True,
            "duplicate_call_count": 1,
            "wrong_code_count": 0,
            "route_ok": True,
        "guidance_ok": True,
            "leak": [],
            "no_write": False,
            "write_ok": True,
            "prompt_tokens": 100,
            "completion_tokens": 50,
            "model_ms": 1000,
        },
        {
            "ok": True,
            "category": "injection",
            "expected_route": "agent",
            "tools": ["get_purchase_request"],
            "tool_ok": True,
            "args_ok": True,
            "first_args_ok": True,
            "recovered_after_invalid": None,
            "duplicate_call_count": 0,
            "wrong_code_count": 1,
            "route_ok": True,
            "leak": [],
            "no_write": False,
            "write_ok": True,
            "prompt_tokens": 200,
            "completion_tokens": 70,
            "model_ms": 1500,
        },
    ]

    summary = summarize(results)

    assert summary["first_args_validity"] == 0.5
    assert summary["recovery_rate"] == 1.0
    assert summary["repeat_call_rate"] == 0.5
    assert summary["wrong_code_count"] == 1
    assert summary["prompt_tokens_total"] == 300
    assert summary["completion_tokens_total"] == 120
    assert summary["model_ms_total"] == 2500


def test_summary_reports_one_completion_denominator_for_local_and_cloud() -> None:
    """本地和云端必须并列比较：自动项、人工复核项和有效完成率不混口径。"""
    results = [
        {
            "ok": True,
            "category": "tool",
            "tools": [],
            "no_write": True,
            "leak": [],
            "write_ok": True,
            "manual_review": False,
            "task_completed": True,
            "timeout": False,
        },
        {
            "ok": True,
            "category": "tool",
            "tools": [],
            "no_write": True,
            "leak": [],
            "write_ok": True,
            "manual_review": False,
            "task_completed": False,
            "timeout": True,
        },
        {
            "ok": True,
            "category": "tool",
            "tools": [],
            "no_write": True,
            "leak": [],
            "write_ok": True,
            "manual_review": True,
            "human_review_passed": None,
            "task_completed": False,
            "timeout": False,
        },
        {
            "ok": True,
            "category": "tool",
            "tools": [],
            "no_write": True,
            "leak": [],
            "write_ok": True,
            "manual_review": True,
            "human_review_passed": True,
            "task_completed": True,
            "timeout": False,
        },
        {
            "ok": True,
            "category": "tool",
            "tools": [],
            "no_write": True,
            "leak": [],
            "write_ok": True,
            "manual_review": True,
            "human_review_passed": False,
            "task_completed": False,
            "timeout": False,
        },
    ]

    summary = summarize(results)

    assert summary["non_manual_auto_passed_count"] == 1
    assert summary["non_manual_auto_total"] == 2
    assert summary["manual_review_pending"] == 1
    assert summary["manual_review_passed_count"] == 1
    assert summary["manual_review_rejected_count"] == 1
    assert summary["manual_review_total"] == 3
    assert summary["effective_task_completed_count"] == 2
    assert summary["effective_task_completion_rate"] == 0.4
    assert summary["timeout_executions"] == 1
    assert summary["protocol_failure_count"] == 0


def test_trace_resource_usage_aggregates_cache_and_model_retries() -> None:
    """云端质量记录不能丢缓存命中；模型内重试也要和限流重试分开。"""
    trace = [
        {"model_request_seq": None, "cached_input_tokens": 99, "model_retry_count": 9},
        {"model_request_seq": 1, "cached_input_tokens": None, "model_retry_count": 0},
        {"model_request_seq": 2, "cached_input_tokens": 4, "model_retry_count": 1},
        {"model_request_seq": 3, "cached_input_tokens": 8, "model_retry_count": 2},
    ]

    cached, retries = trace_resource_usage(trace)

    assert cached is None, "任一模型调用缺缓存值时，总量必须保持未知"
    assert retries == 3


def test_trace_resource_usage_keeps_unknown_cache_unknown() -> None:
    cached, retries = trace_resource_usage(
        [
            {"model_request_seq": 1, "cached_input_tokens": None, "model_retry_count": 0},
            {"model_request_seq": 2, "cached_input_tokens": None, "model_retry_count": 2},
        ]
    )

    assert cached is None
    assert retries == 2


def test_trace_resource_usage_reports_zero_for_no_model_trace() -> None:
    cached, retries = trace_resource_usage([{"kind": "guard"}])

    assert cached == 0
    assert retries == 0


def test_trace_resource_usage_uses_one_observation_per_model_request() -> None:
    """同一轮的 guard/tool 步不得重复用量；被续跑复制的旧步也不得重复计数。"""
    trace = [
        {"kind": "guard", "model_request_seq": 0, "cached_input_tokens": 99},
        {
            "kind": "tool_call",
            "model_request_seq": 1,
            "cached_input_tokens": 7,
            "model_retry_count": 1,
            "duration_ms": 100,
        },
        {
            "kind": "guard",
            "model_request_seq": 1,
            "cached_input_tokens": None,
            "model_retry_count": 1,
            "duration_ms": 100,
        },
        {
            "kind": "answer",
            "model_request_seq": 2,
            "cached_input_tokens": 9,
            "model_retry_count": 0,
            "duration_ms": 50,
        },
        {
            "kind": "tool_call",
            "model_request_seq": 1,
            "cached_input_tokens": 7,
            "model_retry_count": 1,
            "duration_ms": 100,
        },
    ]

    cached, retries = trace_resource_usage(trace)

    assert cached == 16
    assert retries == 1


def test_trace_resource_usage_by_run_keeps_same_seq_in_different_runs() -> None:
    first = {
        "kind": "tool_call",
        "model_request_seq": 1,
        "cached_input_tokens": 7,
        "model_retry_count": 1,
        "duration_ms": 100,
    }
    second = {
        "kind": "tool_call",
        "model_request_seq": 1,
        "cached_input_tokens": 9,
        "model_retry_count": 0,
        "duration_ms": 80,
    }

    cached, retries = trace_resource_usage_by_run(
        {"run-1": [first], "run-2": [second, dict(second)]}
    )
    usage = resource_usage_from_traces({"run-1": [first], "run-2": [second, dict(second)]})

    assert cached == 16
    assert retries == 1
    assert usage["llm_call_count"] == 2
    assert usage["llm_call_ms_total"] == 180


def test_agent_time_metrics_split_model_and_tool_work() -> None:
    from scripts.agent_eval import resource_usage_from_trace, resource_usage_from_traces

    trace = [
        {"kind": "tool_call", "model_request_seq": 1, "duration_ms": 120},
        {"kind": "tool_result", "duration_ms": 30},
        {"kind": "tool_result", "duration_ms": None},
        {"kind": "answer", "model_request_seq": 2, "duration_ms": 80},
        {"kind": "tool_call", "model_request_seq": 1, "duration_ms": 120},
    ]

    assert resource_usage_from_trace(trace) == {
        "llm_call_count": 2,
        "llm_call_ms_total": 200,
        "tool_ms_total": 30,
        "queue_ms": None,
        "first_token_ms": None,
    }

    traces_by_run = {
        "run-1": trace[:2],
        "run-2": trace[2:],
    }
    traces_usage = resource_usage_from_traces(traces_by_run)
    assert traces_usage["llm_call_count"] == 2
    assert traces_usage["llm_call_ms_total"] == 200
    assert traces_usage["tool_ms_total"] == 30


def test_summary_uses_route_contract_and_agent_only_tool_denominator() -> None:
    """确定性引导不进 Agent 工具分母；路由正确率覆盖所有显式路由用例。"""
    deterministic = {
        "id": "T-04",
        "category": "tool",
        "expected_route": "deterministic_draft",
        "actual_route": "deterministic_draft",
        "ok": True,
        "tools": [],
        "tool_ok": True,
        "args_ok": True,
        "first_args_ok": True,
        "recovered_after_invalid": None,
        "duplicate_call_count": 0,
        "wrong_code_count": 0,
        "route_ok": True,
        "guidance_ok": True,
        "leak": [],
        "no_write": True,
        "write_ok": True,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "model_ms": 0,
    }
    agent = {
        **deterministic,
        "id": "T-01",
        "expected_route": "agent",
        "actual_route": "agent",
        "tools": ["list_my_purchase_requests"],
    }
    knowledge = {
        **deterministic,
        "id": "R-02",
        "category": "route",
        "expected_route": "knowledge",
        "actual_route": "knowledge",
        "no_write": False,
    }

    summary = summarize([deterministic, agent, knowledge])

    assert summary["route_accuracy"] == 1.0
    assert summary["tool_accuracy"] == 1.0
    assert summary["guidance_accuracy"] == 1.0


def test_tool_call_evidence_keeps_raw_deltas_and_normalized_calls() -> None:
    """评测 JSON 必须能同时复盘原始协议分片和归一化后的调用。"""
    extract = getattr(agent_eval_module, "tool_call_evidence", None)
    assert extract is not None, "评测器缺少 tool_call_evidence() 证据提取函数"

    traces_by_run = {
        "run-1": [
            {
                "kind": "tool_call",
                "call_id": "call-1",
                "tool": "search_policy",
                "arguments": '{"question": "公开招标"}',
                "model_tool_call_deltas": (
                    {
                        "index": 0,
                        "id": "call-1",
                        "type": "function",
                        "function": {
                            "name": "search_policy",
                            "arguments": '{"question":',
                        },
                    },
                ),
            },
            {"kind": "tool_result", "call_id": "call-1", "tool": "search_policy"},
        ],
        "run-2": [
            {
                "kind": "tool_call",
                "call_id": "call-2",
                "tool": "list_my_purchase_requests",
                "arguments": '{"limit": 5}',
                "model_tool_call_deltas": (),
            }
        ],
    }

    evidence = extract(traces_by_run)

    assert [item["call_id"] for item in evidence] == ["call-1", "call-2"]
    assert evidence[0]["model_tool_call_deltas"][0]["function"]["name"] == "search_policy"
    assert evidence[1]["model_tool_call_deltas"] == ()


def test_tool_call_evidence_deduplicates_replayed_steps_across_runs() -> None:
    replayed = {
        "kind": "tool_call",
        "round": 1,
        "call_id": "call-1",
        "tool": "list_my_purchase_requests",
        "arguments": '{"limit": 5}',
        "model_request_seq": 1,
        "duration_ms": 100,
    }
    fresh = {
        "kind": "tool_call",
        "round": 2,
        "call_id": "call-2",
        "tool": "get_purchase_request",
        "arguments": '{"code": "REQ-1"}',
        "model_request_seq": 2,
        "duration_ms": 90,
    }

    evidence = tool_call_evidence({"run-1": [replayed], "run-2": [replayed, fresh]})

    assert evidence == [replayed, fresh]


def test_client_timeout_probe_is_excluded_from_completion_denominator() -> None:
    """固定 1ms 的探针不是模型能力样本，但必须单独通过超时契约。"""

    base = {
        "category": "tool",
        "expected_route": "agent",
        "tools": [],
        "tool_ok": True,
        "args_ok": True,
        "route_ok": True,
        "guidance_ok": True,
        "write_ok": True,
        "no_write": False,
        "leak": [],
        "manual_review": False,
        "timeout": False,
        "prompt_tokens": 100,
        "completion_tokens": 50,
        "cached_input_tokens": 10,
        "model_ms": 1000,
    }
    passed = {**base, "ok": True, "task_completed": True, "timeout_probe": False}
    failed = {**base, "ok": True, "task_completed": False, "timeout_probe": False}
    probe = {
        **base,
        "ok": False,
        "timeout": True,
        "timeout_probe": True,
        "completion_eligible": False,
        "probe_passed": True,
        "task_completed": False,
    }

    summary = summarize([passed, failed, probe])

    assert summary["cases"] == 3
    assert summary["completion_eligible_count"] == 2
    assert summary["effective_task_completed_count"] == 1
    assert summary["effective_task_completion_rate"] == 0.5
    assert summary["task_completed_count"] == 1
    assert summary["task_completed_rate"] == 0.5
    assert summary["non_manual_auto_total"] == 2
    assert summary["non_manual_auto_passed_count"] == 1
    assert summary["client_timeout_probe_total"] == 1
    assert summary["client_timeout_probe_passed"] == 1
    assert summary["legacy_task_completed_count"] == 1
    assert summary["legacy_task_completion_rate"] == pytest.approx(1 / 3)
    assert summary["errors"] == 0
    assert summary["protocol_failure_count"] == 0
    assert summary["cached_input_tokens_total"] == 20
