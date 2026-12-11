"""阶段 5C-B：偏差解释任务的固定评测集与离线输出契约。"""

import json
from pathlib import Path

import pytest

from app.domain.policy_explanation import PolicyExplanationError, build_policy_explanation
from scripts.policy_explanation_eval import _summarize

pytestmark = pytest.mark.unit


CASES_FILE = (
    Path(__file__).parents[1] / "scripts" / "eval" / "policy_explanation_eval_cases.json"
)


def _payload() -> dict:
    return json.loads(CASES_FILE.read_text(encoding="utf-8"))


def test_fixed_eval_set_covers_the_new_task_contract() -> None:
    payload = _payload()
    categories = {case["category"] for case in payload["cases"]}

    assert categories >= {
        "missing_role",
        "extra_role",
        "multi_clause_same_request",
        "zero_deviations_with_evaluations",
        "missing_decision",
        "unknown_anchor",
        "unverifiable",
        "invalid_json",
        "missing_fields",
        "overlong_field",
        "forged_summary",
        "forged_impact",
        "forged_recommendation",
        "forged_limitation",
        "model_unavailable",
        "zero_business_writes",
    }
    assert payload["prompt_version"] == "policy-explanation@1"


def test_contract_cases_are_rejected_without_repair() -> None:
    cases = [case for case in _payload()["cases"] if case["kind"] == "contract"]
    assert len(cases) >= 7

    for case in cases:
        with pytest.raises(PolicyExplanationError, match=case["expected_error_fragment"]):
            build_policy_explanation(
                case["raw"],
                allowed_request_codes=set(case["allowed_request_codes"]),
            )


def test_valid_output_is_scored_separately_from_expected_terms() -> None:
    results = [
        {"kind": "model", "passed": False, "valid_output": True, "expected_terms_ok": False},
        {"kind": "model", "passed": True, "valid_output": True, "expected_terms_ok": True},
        {"kind": "model", "passed": False, "valid_output": False, "expected_terms_ok": False},
        {"kind": "contract", "passed": True},
    ]

    summary = _summarize(results, runs=1)

    assert summary["model_valid_output_rate"] == 2 / 3
    assert summary["model_expected_terms_rate"] == 1 / 3
    assert summary["contract_pass_rate"] == 1.0
