"""阶段 3 实验 B：确定性 Coordinator 与单 finding LLM Worker。"""

import json

import pytest

from app.domain.policy_explanation import PolicyExplanationError
from scripts.policy_explanation_contract import compose_policy_explanation
from scripts.policy_explanation_worker import (
    build_worker_prompt,
    coordinate_typed_findings,
    parse_worker_output,
    split_worker_findings,
)

pytestmark = pytest.mark.unit


def _evidence() -> dict:
    return {
        "scope": "CURRENT_POLICY_DEVIATIONS",
        "headline": "1 条缺级告警，0 条多级记录；覆盖 1 笔申请",
        "metrics": {
            "alert_count": 1,
            "info_count": 0,
            "deviation_count": 1,
            "actual_evaluated_requests": 1,
            "unanchored_requests": 0,
            "unknown_anchor_pairs": 0,
            "unverifiable_pairs": 0,
        },
        "findings": [
            {
                "request_id": "10000000-0000-4000-8000-000000000001",
                "request_code": "PR-EVAL-MISS",
                "clause_key": "RULE-APPROVE",
                "clause_version": 1,
                "kind": "MISSING",
                "level": "ALERT",
                "missing": ["GM"],
                "missing_labels": ["总经理"],
                "extra": [],
                "extra_labels": [],
                "recommendation": "核查候选人配置。",
                "decision_available": True,
            }
        ],
        "limitations": ["不能把 0 条偏差解释为全局合规"],
    }


def test_worker_prompt_contains_one_finding_and_no_machine_owned_metrics() -> None:
    packets = split_worker_findings(_evidence())
    prompt = json.loads(build_worker_prompt(packets[0]))

    assert len(packets) == 1
    assert prompt["finding"]["request_code"] == "PR-EVAL-MISS"
    assert prompt["finding"]["finding_id"].startswith("F-")
    assert "metrics" not in prompt
    assert prompt["machine_owned"] == ["summary", "impact", "global_metrics"]


async def test_coordinator_calls_workers_serially_and_owns_global_output() -> None:
    evidence = _evidence()
    packets = split_worker_findings(evidence)
    finding_id = packets[0]["finding"]["finding_id"]
    calls: list[str] = []

    async def worker(packet: dict) -> tuple[str, dict, int]:
        calls.append(packet["finding"]["finding_id"])
        raw = json.dumps(
            {
                "finding_id": finding_id,
                "explanation": "PR-EVAL-MISS 缺少总经理审批。",
                "recommendations": ["核查总经理候选人。"],
            },
            ensure_ascii=False,
        )
        return raw, {"prompt_tokens": 10, "completion_tokens": 5}, 20

    output, call_records = await coordinate_typed_findings(evidence, worker)
    composed = compose_policy_explanation(output, evidence)

    assert calls == [finding_id]
    assert len(call_records) == 1
    assert call_records[0]["latency_ms"] == 20
    assert output.limitations == ("不能把 0 条偏差解释为全局合规",)
    assert "PR-EVAL-MISS" in composed.summary
    assert "实际评估申请数=1" in composed.summary
    assert composed.impact == "PR-EVAL-MISS 缺少总经理审批。"


async def test_zero_findings_do_not_call_worker() -> None:
    evidence = _evidence()
    evidence["findings"] = []

    async def worker(packet: dict) -> tuple[str, dict, int]:
        raise AssertionError("零偏差不应调用 Worker")

    output, call_records = await coordinate_typed_findings(evidence, worker)

    assert output.finding_explanations == ()
    assert call_records == []


async def test_worker_wrong_id_or_invalid_shape_is_rejected_without_repair() -> None:
    evidence = _evidence()
    finding_id = split_worker_findings(evidence)[0]["finding"]["finding_id"]

    wrong_id = json.dumps(
        {"finding_id": "F-UNKNOWN", "explanation": "解释", "recommendations": []},
        ensure_ascii=False,
    )
    invalid_shape = json.dumps(
        {"finding_id": finding_id, "explanation": "解释", "recommendations": "不是数组"},
        ensure_ascii=False,
    )

    with pytest.raises(PolicyExplanationError, match="F-UNKNOWN"):
        parse_worker_output(wrong_id, split_worker_findings(evidence)[0])
    with pytest.raises(PolicyExplanationError, match="recommendations"):
        parse_worker_output(invalid_shape, split_worker_findings(evidence)[0])
