"""阶段 5B：偏差证据卡的 LLM 归纳输出契约。

模型输出必须先过形状校验；引用申请单号时只能使用证据卡里的事实，
防止模型把别的单据或自己编造的编号混进结论。
"""

import pytest

from app.domain.policy_explanation import (
    PolicyExplanationError,
    build_policy_explanation,
)

pytestmark = pytest.mark.unit


def test_parses_json_code_fence_and_keeps_structured_fields() -> None:
    raw = '''```json
{
  "summary": "1 条缺级告警来自 PR-2026-A。",
  "impact": "缺失财务复核，预算与付款控制可能被绕过。",
  "recommendations": ["核查 PR-2026-A 的候选人配置。"],
  "limitations": ["样本只覆盖当前偏差报告。"]
}
```'''
    result = build_policy_explanation(
        raw,
        allowed_request_codes={"PR-2026-A"},
    )

    assert result.summary == "1 条缺级告警来自 PR-2026-A。"
    assert result.impact.startswith("缺失财务复核")
    assert result.recommendations == ("核查 PR-2026-A 的候选人配置。",)
    assert result.limitations == ("样本只覆盖当前偏差报告。",)


def test_invalid_json_is_rejected_not_fixed_silently() -> None:
    with pytest.raises(PolicyExplanationError, match="JSON"):
        build_policy_explanation("{" , allowed_request_codes=set())


def test_unknown_request_code_is_rejected() -> None:
    raw = '{"summary":"见 PR-GHOST","impact":"影响","recommendations":[],"limitations":[]}'
    with pytest.raises(PolicyExplanationError, match="PR-GHOST"):
        build_policy_explanation(raw, allowed_request_codes={"PR-REAL"})


def test_unknown_request_code_in_limitations_is_rejected() -> None:
    raw = '{"summary":"结论","impact":"影响","recommendations":[],"limitations":["参见 PR-GHOST"]}'

    with pytest.raises(PolicyExplanationError, match="PR-GHOST"):
        build_policy_explanation(raw, allowed_request_codes={"PR-REAL"})


def test_empty_or_non_list_fields_are_rejected() -> None:
    raw = '{"summary":"","impact":"影响","recommendations":"不是数组","limitations":[]}'
    with pytest.raises(PolicyExplanationError):
        build_policy_explanation(raw, allowed_request_codes=set())
