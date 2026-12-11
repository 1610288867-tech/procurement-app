"""阶段 2 实验 A：强类型证据契约的离线机制测试。"""

import json

import pytest

from app.domain.policy_explanation import PolicyExplanationError
from scripts.policy_explanation_contract import (
    build_typed_contract_prompt,
    build_typed_evidence,
    compose_policy_explanation,
    parse_typed_contract_output,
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


def test_typed_evidence_assigns_stable_ids_and_hides_machine_owned_numbers() -> None:
    first = build_typed_evidence(_evidence())
    second = build_typed_evidence(_evidence())
    prompt = json.loads(build_typed_contract_prompt(first))

    assert first["findings"][0]["finding_id"] == second["findings"][0]["finding_id"]
    assert first["findings"][0]["finding_id"].startswith("F-")
    assert "metrics" not in prompt
    assert prompt["machine_owned"] == ["summary", "impact", "global_metrics"]
    assert prompt["findings"][0]["request_code"] == "PR-EVAL-MISS"


def test_contract_output_is_parsed_and_backend_owns_global_facts() -> None:
    evidence = build_typed_evidence(_evidence())
    finding_id = evidence["findings"][0]["finding_id"]
    raw = json.dumps(
        {
            "finding_explanations": [
                {
                    "finding_id": finding_id,
                    "explanation": "PR-EVAL-MISS 缺少总经理审批。",
                    "recommendations": ["核查总经理候选人。"],
                }
            ],
            "limitations": ["不能把 0 条偏差解释为全局合规"],
        },
        ensure_ascii=False,
    )

    parsed = parse_typed_contract_output(raw, evidence)
    composed = compose_policy_explanation(parsed, evidence)

    assert "PR-EVAL-MISS" in composed.summary
    assert "总经理" in composed.summary
    assert "实际评估申请数=1" in composed.summary
    assert composed.impact == "PR-EVAL-MISS 缺少总经理审批。"
    assert composed.recommendations == ("核查总经理候选人。",)
    assert composed.limitations == ("不能把 0 条偏差解释为全局合规",)


def test_contract_rejects_unknown_duplicate_or_missing_finding_ids() -> None:
    evidence = build_typed_evidence(_evidence())
    finding_id = evidence["findings"][0]["finding_id"]

    unknown = json.dumps(
        {
            "finding_explanations": [
                {"finding_id": "F-UNKNOWN", "explanation": "解释", "recommendations": []}
            ],
            "limitations": [],
        },
        ensure_ascii=False,
    )
    duplicate = json.dumps(
        {
            "finding_explanations": [
                {"finding_id": finding_id, "explanation": "解释", "recommendations": []},
                {"finding_id": finding_id, "explanation": "重复", "recommendations": []},
            ],
            "limitations": [],
        },
        ensure_ascii=False,
    )
    missing = json.dumps({"finding_explanations": [], "limitations": []}, ensure_ascii=False)

    with pytest.raises(PolicyExplanationError, match="F-UNKNOWN"):
        parse_typed_contract_output(unknown, evidence)
    with pytest.raises(PolicyExplanationError, match="重复"):
        parse_typed_contract_output(duplicate, evidence)
    with pytest.raises(PolicyExplanationError, match="缺少"):
        parse_typed_contract_output(missing, evidence)


def test_contract_rejects_forged_request_codes_and_changed_limitations() -> None:
    evidence = build_typed_evidence(_evidence())
    finding_id = evidence["findings"][0]["finding_id"]

    forged = json.dumps(
        {
            "finding_explanations": [
                {
                    "finding_id": finding_id,
                    "explanation": "参见 PR-GHOST。",
                    "recommendations": [],
                }
            ],
            "limitations": ["不能把 0 条偏差解释为全局合规"],
        },
        ensure_ascii=False,
    )
    changed = json.dumps(
        {
            "finding_explanations": [
                {"finding_id": finding_id, "explanation": "解释。", "recommendations": []}
            ],
            "limitations": ["样本量小"],
        },
        ensure_ascii=False,
    )

    with pytest.raises(PolicyExplanationError, match="PR-GHOST"):
        parse_typed_contract_output(forged, evidence)
    with pytest.raises(PolicyExplanationError, match="limitations"):
        parse_typed_contract_output(changed, evidence)


def test_zero_findings_require_empty_model_array_and_backend_owns_coverage() -> None:
    evidence = _evidence()
    evidence["headline"] = "0 条缺级告警，0 条多级记录；覆盖 5 笔申请"
    evidence["metrics"]["actual_evaluated_requests"] = 5
    evidence["findings"] = []
    typed = build_typed_evidence(evidence)
    raw = json.dumps(
        {
            "finding_explanations": [],
            "limitations": ["不能把 0 条偏差解释为全局合规"],
        },
        ensure_ascii=False,
    )

    parsed = parse_typed_contract_output(raw, typed)
    composed = compose_policy_explanation(parsed, typed)

    assert typed["findings"] == []
    assert "实际评估申请数=5" in composed.summary
    assert "不能把 0 条偏差解释为全局合规" in composed.limitations
