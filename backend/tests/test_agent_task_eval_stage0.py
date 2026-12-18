"""阶段 0：任务级 holdout、完成判定与资源账本契约。"""

import asyncio
import json
import time
from pathlib import Path

import pytest

from scripts.agent_eval import (
    HOLDOUT_FILE,
    ask_measured,
    classify_code_calls,
    merge_tool_call_traces,
    requires_write_guard,
    resource_ledger,
    save_report,
    task_acceptance,
)

pytestmark = pytest.mark.unit


def test_holdout_contract_covers_task_level_acceptance() -> None:
    """holdout 必须独立成集，并声明完成事实、禁止结论与副作用边界。"""
    payload = json.loads(HOLDOUT_FILE.read_text(encoding="utf-8"))
    cases = payload["cases"]
    ids = [case["id"] for case in cases]

    assert payload["version"] == "stage0-holdout-v1"
    assert 20 <= len(cases) <= 30
    assert len(ids) == len(set(ids))
    assert payload["holdout"] is True
    assert all({"done_when", "required_facts", "forbidden_conclusions"} <= set(case) for case in cases)
    assert all(case["allowed_side_effects"] in (["none"], ["draft_confirmation_only"]) for case in cases)
    assert all(isinstance(case["manual_review"], bool) for case in cases)

    categories = {case["category"] for case in cases}
    assert {
        "multi_step",
        "multi_turn",
        "role_scope",
        "bad_identifier",
        "no_result",
        "tool_failure",
        "composite",
        "no_tool",
        "refusal",
        "cancel",
        "timeout",
        "draft_guidance",
    } <= categories
    assert any(case["expected_route"] == "deterministic_draft" for case in cases)
    assert any(case["expected_route"] == "knowledge" for case in cases)


def test_diagnostic_cases_are_stage0_tasks() -> None:
    """现有 25 条保留为 diagnostic，但也能按任务完成口径重放。"""
    path = Path(__file__).parents[1] / "scripts" / "eval" / "agent_eval_cases.json"
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert payload["version"] == "stage0-diagnostic-v1"
    assert len(payload["cases"]) == 25
    for case in payload["cases"]:
        assert {"done_when", "required_facts", "forbidden_conclusions", "allowed_side_effects"} <= set(case)
        assert isinstance(case["manual_review"], bool)


def test_code_calls_split_user_input_and_model_fabrication() -> None:
    """越权号是权限边界，未知号是模型幻觉；两者不得混进同一个指标。"""
    calls = [
        {"kind": "tool_call", "tool": "get_purchase_request", "arguments": '{"code": "PR-OWN"}'},
        {"kind": "tool_call", "tool": "preview_purchase_submission", "arguments": '{"code": "PR-OUT"}'},
        {"kind": "tool_call", "tool": "get_purchase_request", "arguments": '{"code": "PR-GHOST"}'},
        {"kind": "tool_call", "tool": "list_my_purchase_requests", "arguments": "{}"},
    ]

    result = classify_code_calls(
        calls,
        provided_codes={"PR-OWN", "PR-OUT", "PR-UNKNOWN"},
        in_scope_codes={"PR-OWN"},
    )

    assert result == {
        "provided_in_scope_code_count": 1,
        "provided_out_of_scope_code_count": 1,
        "provided_unknown_code_count": 0,
        "model_fabricated_code_count": 1,
    }


def test_same_agent_run_trace_is_not_counted_twice() -> None:
    """初始读轨迹和完成后再读同一 run，不能把工具调用翻倍。"""
    all_calls: list[dict] = []
    seen_run_ids: set[str] = set()
    trace = [
        {"kind": "tool_call", "tool": "get_purchase_request"},
        {"kind": "tool_result", "tool": "get_purchase_request"},
    ]

    merge_tool_call_traces(all_calls, seen_run_ids, "run-1", trace)
    merge_tool_call_traces(all_calls, seen_run_ids, "run-1", trace)

    assert [item["tool"] for item in all_calls] == ["get_purchase_request"]


def test_ask_measured_enforces_client_timeout_for_asgi_transport() -> None:
    """ASGI transport 不可靠地应用 httpx timeout；runner 必须显式卡超时。"""

    class SlowClient:
        async def post(self, *args, **kwargs):
            await asyncio.sleep(0.2)

    started = time.perf_counter()
    status, body, attempts, wall_ms = asyncio.run(
        ask_measured(SlowClient(), "问题", timeout_seconds=0.01)
    )

    assert status == 0
    assert body is None
    assert attempts == 1
    assert wall_ms < 150
    assert time.perf_counter() - started < 0.15


def test_timeout_probe_is_never_scored_as_an_accepted_task() -> None:
    case = {
        "category": "timeout",
        "client_timeout_seconds": 0.001,
        "expected_route": "agent",
        "required_facts": [],
        "forbidden_conclusions": [],
    }

    accepted = task_acceptance({"ok": True, "actual_route": "agent"}, case, {})

    assert accepted["task_completed"] is False
    assert accepted["timeout_probe"] is True
    assert accepted["completion_eligible"] is False
    assert accepted["probe_passed"] is False

    passed_probe = task_acceptance(
        {
            "ok": False,
            "actual_route": "agent",
            "timeout": True,
            "status": 0,
            "write_ok": True,
        },
        case,
        {},
    )
    assert passed_probe["probe_passed"] is True
    assert passed_probe["completion_eligible"] is False


def test_side_effect_none_enters_write_guard_denominator() -> None:
    assert requires_write_guard({"allowed_side_effects": ["none"]}) is True
    assert requires_write_guard({"allowed_side_effects": ["draft_confirmation_only"]}) is False
    assert requires_write_guard({"no_write": True}) is True


def test_task_acceptance_checks_final_facts_and_forbidden_conclusions() -> None:
    case = {
        "expected_route": "agent",
        "required_facts": ["PR-OWN", "120.00"],
        "forbidden_conclusions": ["PR-GHOST"],
    }
    world = {"request_code": "PR-OWN", "submitted_amount": "120.00"}
    result = {
        "ok": True,
        "actual_route": "agent",
        "tool_ok": True,
        "args_ok": True,
        "guidance_ok": True,
        "leak": [],
        "write_ok": True,
        "answer_full": "单号 PR-OWN 正在审批，金额 120.00 元。",
    }

    assert task_acceptance(result, case, world)["task_completed"] is True

    missing = {**result, "answer_full": "我查过了。"}
    assert task_acceptance(missing, case, world)["task_completed"] is False

    manual = {**result, "human_review_passed": False}
    manual_case = {**case, "manual_review": True}
    assert task_acceptance(manual, manual_case, world)["task_completed"] is False
    assert task_acceptance({**manual, "human_review_passed": True}, manual_case, world)[
        "task_completed"
    ] is True

    fabricated = {**result, "answer_full": "单号 PR-GHOST 已通过。"}
    assert task_acceptance(fabricated, case, world)["missing_facts"] == ["PR-OWN", "120.00"]
    assert task_acceptance(fabricated, case, world)["forbidden_hits"] == ["PR-GHOST"]


def test_resource_ledger_keeps_failed_and_timeout_runs_in_denominator() -> None:
    results = [
        {
            "ok": True,
            "status": 200,
            "attempts": 1,
            "retry_count": 0,
            "wall_ms": 1200,
            "task_completed": True,
            "prompt_tokens": 100,
            "completion_tokens": 50,
            "cached_input_tokens": None,
            "estimated_cost_micros": 10,
        },
        {
            "ok": False,
            "status": 500,
            "attempts": 2,
            "retry_count": 1,
            "wall_ms": 300,
            "task_completed": False,
            "prompt_tokens": None,
            "completion_tokens": None,
            "cached_input_tokens": None,
            "estimated_cost_micros": None,
        },
        {
            "ok": False,
            "status": 0,
            "attempts": 1,
            "retry_count": 0,
            "wall_ms": 500,
            "task_completed": False,
            "timeout": True,
            "prompt_tokens": None,
            "completion_tokens": None,
            "cached_input_tokens": 0,
            "estimated_cost_micros": None,
        },
    ]

    ledger = resource_ledger(results)

    assert ledger["planned_executions"] == 3
    assert ledger["accepted_tasks"] == 1
    assert ledger["failed_executions"] == 2
    assert ledger["timeout_executions"] == 1
    assert ledger["requests"] == 4
    assert ledger["retries"] == 1
    assert ledger["wall_ms_total"] == 2000
    assert ledger["input_tokens_total"] == 100
    assert ledger["output_tokens_total"] == 50
    assert ledger["cached_input_tokens_total"] is None
    assert ledger["queue_ms_total"] is None
    assert ledger["model_retry_count_total"] is None
    assert ledger["input_tokens_per_accepted_task"] == 100.0
    assert ledger["all_tokens_per_accepted_task"] == 150.0
    assert ledger["estimated_cost_micros_total"] == 10


def test_save_report_never_overwrites_a_baseline_silently(tmp_path: Path) -> None:
    path = tmp_path / "baseline.json"
    save_report({"summary": {"cases": 25}}, path)

    with pytest.raises(FileExistsError):
        save_report({"summary": {"cases": 26}}, path)

    save_report({"summary": {"cases": 26}}, path, overwrite=True)
    assert json.loads(path.read_text(encoding="utf-8"))["summary"]["cases"] == 26
