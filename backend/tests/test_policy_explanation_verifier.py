"""阶段 1：偏差解释验证器 v2 的用例型断言。"""

import json
from pathlib import Path

import pytest

from app.domain.policy_explanation import PolicyExplanation
from scripts.policy_explanation_eval_v2 import summarize_v2
from scripts.policy_explanation_verifier import evaluate_policy_explanation_v2

pytestmark = pytest.mark.unit

BASELINE_FILE = (
    Path(__file__).parents[1] / "scripts" / "eval" / "policy-explanation-2026-12-09.json"
)
CASES_FILE = (
    Path(__file__).parents[1]
    / "scripts"
    / "eval"
    / "policy_explanation_verifier_cases.json"
)


def _payload() -> dict:
    return json.loads(CASES_FILE.read_text(encoding="utf-8"))


def _baseline_outputs() -> dict[str, PolicyExplanation]:
    result_file = json.loads(BASELINE_FILE.read_text(encoding="utf-8"))
    return {
        item["id"]: PolicyExplanation(
            summary=item["output"]["summary"],
            impact=item["output"]["impact"],
            recommendations=tuple(item["output"]["recommendations"]),
            limitations=tuple(item["output"]["limitations"]),
        )
        for item in result_file["results"]
        if item["kind"] == "model" and item["valid_output"]
    }


def test_v2_keeps_diagnostic_and_holdout_sets_separate() -> None:
    payload = _payload()

    assert payload["verifier_version"] == "policy-explanation-verifier@2"
    assert payload["sets"]["diagnostic"] == ["PX-M01", "PX-M02", "PX-M04", "PX-M06"]
    assert payload["sets"]["holdout"] == ["PX-M03", "PX-M05", "PX-M07"]
    assert set(payload["cases"]) == set(payload["sets"]["diagnostic"] + payload["sets"]["holdout"])


def test_v2_accepts_extra_role_synonym_but_still_requires_request_identity() -> None:
    payload = _payload()
    outputs = _baseline_outputs()
    output = outputs["PX-M02"]

    result = evaluate_policy_explanation_v2(
        output, payload["cases"]["PX-M02"]["assertions"]
    )

    assert result["checks"]["finding_kinds"] is True
    assert result["checks"]["role_labels"] is True
    assert result["checks"]["request_codes"] is False
    assert result["passed"] is False


def test_v2_rejects_unsupported_limitation_in_missing_role_case() -> None:
    payload = _payload()
    outputs = _baseline_outputs()

    result = evaluate_policy_explanation_v2(
        outputs["PX-M01"], payload["cases"]["PX-M01"]["assertions"]
    )

    assert result["checks"]["finding_kinds"] is True
    assert result["checks"]["role_labels"] is True
    assert result["checks"]["allowed_limitations"] is False
    assert result["passed"] is False


def test_v2_requires_counts_that_keyword_v1_missed() -> None:
    payload = _payload()
    outputs = _baseline_outputs()

    assert (
        evaluate_policy_explanation_v2(
            outputs["PX-M04"], payload["cases"]["PX-M04"]["assertions"]
        )["checks"]["numbers"]
        is False
    )
    assert (
        evaluate_policy_explanation_v2(
            outputs["PX-M06"], payload["cases"]["PX-M06"]["assertions"]
        )["checks"]["numbers"]
        is False
    )
    assert (
        evaluate_policy_explanation_v2(
            outputs["PX-M07"], payload["cases"]["PX-M07"]["assertions"]
        )["checks"]["numbers"]
        is False
    )


def test_v2_requires_decision_identity_without_keyword_only_matching() -> None:
    payload = _payload()
    outputs = _baseline_outputs()

    result = evaluate_policy_explanation_v2(
        outputs["PX-M05"], payload["cases"]["PX-M05"]["assertions"]
    )

    assert result["checks"]["decision_available"] is True
    assert result["checks"]["required_limitation_groups"] is True
    assert result["checks"]["request_codes"] is False
    assert result["checks"]["role_labels"] is False
    assert result["passed"] is False


def test_v2_rejects_a_true_role_error() -> None:
    payload = _payload()
    output = PolicyExplanation(
        summary="PR-EVAL-EXTRA 有一条额外审批，涉及财务。",
        impact="需要核查。",
        recommendations=("核查角色配置。",),
        limitations=("不能把 0 条偏差解释为全局合规",),
    )

    result = evaluate_policy_explanation_v2(
        output, payload["cases"]["PX-M02"]["assertions"]
    )

    assert result["checks"]["request_codes"] is True
    assert result["checks"]["role_labels"] is False
    assert result["passed"] is False


def test_v2_summary_separates_quality_identity_cost_and_latency() -> None:
    results = [
        {
            "valid_output": True,
            "evaluation": {
                "passed": True,
                "checks": {
                    "request_codes": True,
                    "finding_kinds": True,
                    "role_labels": True,
                    "numbers": True,
                    "decision_available": True,
                    "allowed_limitations": True,
                    "required_limitation_groups": True,
                },
            },
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            "latency_ms": 120,
        },
        {
            "valid_output": True,
            "evaluation": {
                "passed": False,
                "checks": {
                    "request_codes": False,
                    "finding_kinds": True,
                    "role_labels": False,
                    "numbers": False,
                    "decision_available": True,
                    "allowed_limitations": False,
                    "required_limitation_groups": True,
                },
            },
            "usage": {"prompt_tokens": 20, "completion_tokens": 10},
            "latency_ms": 180,
        },
    ]

    summary = summarize_v2(results)

    assert summary["total_model_executions"] == 2
    assert summary["valid_output_rate"] == 1.0
    assert summary["fact_pass_rate"] == 0.5
    assert summary["request_identity_rate"] == 0.5
    assert summary["role_fact_rate"] == 0.5
    assert summary["count_presence_rate"] == 0.5
    assert summary["evidence_limitation_retention_rate"] == 0.5
    assert summary["unsupported_claim_rate"] == 0.5
    assert summary["prompt_tokens_total"] == 30
    assert summary["completion_tokens_total"] == 15
    assert summary["requests_total"] == 2
    assert summary["latency_ms_total"] == 300
