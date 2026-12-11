"""偏差解释验证器 v2：用例型事实断言，不做全局关键词匹配。

v1 的关键事实指标保留为历史基线；本模块按每条用例的证据类型核对：
申请编号、偏差类别、角色标签、可判定数量、决策状态和证据限制。
同义表达不要求命中固定词，但证据外限制语会被拒绝。
"""

from __future__ import annotations

import re
from typing import Any

_FINDING_KIND_TERMS = {
    "MISSING": ("缺级", "缺失", "缺少"),
    "EXTRA": ("多级", "额外", "多出"),
}
_DECISION_MISSING_TERMS = (
    "缺少决策记录",
    "缺失决策记录",
    "没有决策记录",
    "决策记录缺失",
    "决策缺失",
    "MISSING_DECISION_RECORD",
)
_LIMITATION_TERMS = {
    "MISSING_DECISION_RECORD": (
        "缺少决策记录",
        "缺失决策记录",
        "没有决策记录",
        "决策记录缺失",
        "MISSING_DECISION_RECORD",
    ),
    "UNANCHORED_REQUESTS": ("UNANCHORED_REQUESTS", "未锚定"),
    "UNKNOWN_ANCHOR_PAIRS": ("UNKNOWN_ANCHOR_PAIRS", "未知锚点"),
    "UNVERIFIABLE_CLAUSE_PAIRS": (
        "UNVERIFIABLE_CLAUSE_PAIRS",
        "不可核查",
        "无法核查",
        "无法验证",
    ),
    "不能把 0 条偏差解释为全局合规": (
        "不能把 0 条偏差解释为全局合规",
        "不能将 0 条偏差解释为全局合规",
        "不能作为全局合规结论",
    ),
}


def _explanation_text(explanation: Any) -> str:
    return " ".join(
        (
            explanation.summary,
            explanation.impact,
            *explanation.recommendations,
            *explanation.limitations,
        )
    )


def _contains_any(text: str, terms: tuple[str, ...]) -> bool:
    return any(term in text for term in terms)


def _assert_request_codes(text: str, expected: list[str]) -> bool:
    return all(code in text for code in expected)


def _assert_finding_kinds(text: str, expected: list[str]) -> bool:
    return all(_contains_any(text, _FINDING_KIND_TERMS.get(kind, ())) for kind in expected)


def _assert_role_labels(text: str, expected: list[Any]) -> bool:
    sentences = [sentence for sentence in re.split(r"[。！？;\n]", text) if sentence]
    default_contexts = ("缺失", "缺少", "缺级", "额外", "多级", "多出")
    return all(
        any(
            label in sentence
            and any(term in sentence for term in contexts)
            for sentence in sentences
        )
        for item in expected
        for label, contexts in (
            (
                (item, default_contexts)
                if isinstance(item, str)
                else (item["label"], tuple(item.get("contexts", default_contexts)))
            ),
        )
    )


def _assert_numbers(text: str, assertions: list[dict[str, Any]]) -> bool:
    synonyms = assertions[-1].get("number_synonyms", {}) if assertions else {}
    return all(
        _contains_any(
            text,
            tuple(synonyms.get(str(assertion["value"]), (str(assertion["value"]),))),
        )
        for assertion in assertions
    )


def _assert_decision_available(text: str, expected: bool) -> bool:
    missing_claim = _contains_any(text, _DECISION_MISSING_TERMS)
    return not missing_claim if expected else missing_claim


def _assert_allowed_limitations(explanation: Any, expected: list[str]) -> bool:
    allowed_groups = [
        _LIMITATION_TERMS.get(limitation, (limitation,)) for limitation in expected
    ]
    return all(
        any(_contains_any(limitation, group) for group in allowed_groups)
        for limitation in explanation.limitations
    )


def _assert_required_limitations(explanation: Any, expected_groups: list[list[str]]) -> bool:
    return all(
        any(_contains_any(limitation, tuple(group)) for limitation in explanation.limitations)
        for group in expected_groups
    )


def evaluate_policy_explanation_v2(
    explanation: Any,
    assertions: dict[str, Any],
) -> dict[str, Any]:
    """按用例证据核对解释；返回逐项布尔结果，不修改模型输出。"""

    text = _explanation_text(explanation)
    checks = {
        "request_codes": _assert_request_codes(text, assertions.get("request_codes", [])),
        "finding_kinds": _assert_finding_kinds(text, assertions.get("finding_kinds", [])),
        "role_labels": _assert_role_labels(text, assertions.get("role_labels", [])),
        "numbers": _assert_numbers(text, assertions.get("numbers", [])),
        "decision_available": _assert_decision_available(
            text, bool(assertions.get("decision_available", True))
        ),
        "allowed_limitations": _assert_allowed_limitations(
            explanation, assertions.get("allowed_limitations", [])
        ),
        "required_limitation_groups": _assert_required_limitations(
            explanation, assertions.get("required_limitation_groups", [])
        ),
    }
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "failed_checks": sorted(key for key, value in checks.items() if not value),
    }


__all__ = ["evaluate_policy_explanation_v2"]
