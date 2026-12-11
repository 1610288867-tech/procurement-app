"""阶段 5B：偏差证据卡 LLM 归纳的输出契约与校验。

模型只负责归纳 `PolicyDeviationAnalysis`；本模块负责把它的输出变成
可展示的结构化结论。校验失败的输出不会被“悄悄修好”，也不会直接给用户。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass


class PolicyExplanationError(ValueError):
    """模型输出不符合解释契约。"""


@dataclass(frozen=True)
class PolicyExplanation:
    summary: str
    impact: str
    recommendations: tuple[str, ...]
    limitations: tuple[str, ...]


def build_policy_explanation(
    raw: str,
    *,
    allowed_request_codes: set[str],
) -> PolicyExplanation:
    """解析并校验模型 JSON；`allowed_request_codes` 是防幻觉的引用白名单。"""
    text = (raw or "").strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()

    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise PolicyExplanationError(f"模型输出不是合法 JSON：{exc}") from exc
    if not isinstance(value, dict):
        raise PolicyExplanationError("模型输出必须是 JSON 对象")

    required = {"summary", "impact", "recommendations", "limitations"}
    missing = sorted(required - set(value))
    if missing:
        raise PolicyExplanationError(f"模型输出缺少字段：{'、'.join(missing)}")

    summary = value["summary"]
    impact = value["impact"]
    recommendations = value["recommendations"]
    limitations = value["limitations"]
    if not isinstance(summary, str) or not summary.strip() or len(summary) > 500:
        raise PolicyExplanationError("summary 必须是 1–500 字的字符串")
    if not isinstance(impact, str) or not impact.strip() or len(impact) > 800:
        raise PolicyExplanationError("impact 必须是 1–800 字的字符串")
    if not isinstance(recommendations, list) or not all(
        isinstance(item, str) and item.strip() and len(item) <= 300
        for item in recommendations
    ):
        raise PolicyExplanationError("recommendations 必须是不超过 300 字的字符串数组")
    if not isinstance(limitations, list) or not all(
        isinstance(item, str) and item.strip() and len(item) <= 300
        for item in limitations
    ):
        raise PolicyExplanationError("limitations 必须是不超过 300 字的字符串数组")

    mentioned = set(
        re.findall(
            r"PR-[A-Z0-9-]+",
            " ".join((summary, impact, *recommendations, *limitations)),
        )
    )
    unknown = sorted(mentioned - allowed_request_codes)
    if unknown:
        raise PolicyExplanationError(
            f"模型引用了证据卡之外的申请单号：{'、'.join(unknown)}"
        )

    return PolicyExplanation(
        summary=summary.strip(),
        impact=impact.strip(),
        recommendations=tuple(item.strip() for item in recommendations),
        limitations=tuple(item.strip() for item in limitations),
    )


__all__ = [
    "PolicyExplanation",
    "PolicyExplanationError",
    "build_policy_explanation",
]
