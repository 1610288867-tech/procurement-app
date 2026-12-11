"""阶段 4：通用 Agent 可靠性评测指标。"""

import json

import pytest

from app.application.tools import tool_specs
from scripts.agent_eval import reliability_metrics, summarize

pytestmark = pytest.mark.unit


def _call(tool: str, arguments: dict) -> dict:
    return {
        "kind": "tool_call",
        "tool": tool,
        "arguments": json.dumps(arguments),
    }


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
            "tools": ["list_my_purchase_requests", "list_my_purchase_requests"],
            "tool_ok": True,
            "args_ok": False,
            "first_args_ok": False,
            "recovered_after_invalid": True,
            "duplicate_call_count": 1,
            "wrong_code_count": 0,
            "route_ok": True,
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
