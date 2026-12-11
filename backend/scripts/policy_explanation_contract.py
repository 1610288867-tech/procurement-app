"""实验 A：偏差解释的强类型证据契约。

本模块是离线实验机制，不改生产 API。模型只解释带稳定引用的单条 finding；
全局 summary、metrics 和 impact 汇总由本模块生成，坏输出直接拒绝。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from app.domain.policy_explanation import PolicyExplanation, PolicyExplanationError

CONTRACT_VERSION = "policy-explanation-typed@1"
_REQUIRED_OUTPUT_FIELDS = {"finding_explanations", "limitations"}
_REQUIRED_ITEM_FIELDS = {"finding_id", "explanation", "recommendations"}
_KIND_LABELS = {"MISSING": "缺级", "EXTRA": "多级"}
_METRIC_LABELS = {
    "deviation_count": "偏差数量",
    "actual_evaluated_requests": "实际评估申请数",
    "unanchored_requests": "未锚定申请数",
    "unknown_anchor_pairs": "未知锚点数量",
    "unverifiable_pairs": "不可核查数量",
}


@dataclass(frozen=True)
class TypedFindingExplanation:
    finding_id: str
    explanation: str
    recommendations: tuple[str, ...]


@dataclass(frozen=True)
class TypedContractOutput:
    finding_explanations: tuple[TypedFindingExplanation, ...]
    limitations: tuple[str, ...]


def _finding_id(finding: dict[str, Any]) -> str:
    identity = json.dumps(
        [
            finding.get("request_id"),
            finding.get("clause_key"),
            finding.get("clause_version"),
            finding.get("kind"),
            finding.get("missing", []),
            finding.get("extra", []),
        ],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:12]
    return f"F-{digest}"


def build_typed_evidence(evidence: dict[str, Any]) -> dict[str, Any]:
    """为 finding 建立稳定引用；不修改输入证据。"""

    typed_findings: list[dict[str, Any]] = []
    for finding in evidence.get("findings", []):
        typed = dict(finding)
        typed["finding_id"] = _finding_id(finding)
        typed_findings.append(typed)
    return {
        "scope": evidence.get("scope"),
        "headline": evidence.get("headline"),
        "metrics": dict(evidence.get("metrics", {})),
        "findings": typed_findings,
        "limitations": list(evidence.get("limitations", [])),
    }


def build_typed_contract_prompt(evidence: dict[str, Any]) -> str:
    """构造给模型的契约提示；全局数字不交给模型复述。"""

    return json.dumps(
        {
            "contract_version": CONTRACT_VERSION,
            "machine_owned": ["summary", "impact", "global_metrics"],
            "findings": evidence.get("findings", []),
            "evidence_limitations": evidence.get("limitations", []),
            "output_contract": {
                "finding_explanations": [
                    {
                        "finding_id": "证据中的 finding_id",
                        "explanation": "1-500 字，只解释该 finding",
                        "recommendations": ["0-300 字"],
                    }
                ],
                "limitations": "逐条保留 evidence_limitations，顺序可以不同",
            },
            "rules": [
                "只解释 findings 中的事实，不要新增申请单号、角色或数字。",
                "不要复述全局 summary、impact 或 metrics。",
                "只输出 UTF-8 JSON，不要 Markdown。",
            ],
        },
        ensure_ascii=False,
    )


def _parse_json_object(raw: str) -> dict[str, Any]:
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
    return value


def _validate_strings(values: Any, field: str, max_length: int) -> list[str]:
    if not isinstance(values, list) or not all(
        isinstance(value, str) and value.strip() and len(value) <= max_length
        for value in values
    ):
        raise PolicyExplanationError(f"{field} 必须是不超过 {max_length} 字的字符串数组")
    return [value.strip() for value in values]


def parse_typed_contract_output(
    raw: str,
    evidence: dict[str, Any],
) -> TypedContractOutput:
    value = _parse_json_object(raw)
    missing_fields = sorted(_REQUIRED_OUTPUT_FIELDS - set(value))
    if missing_fields:
        raise PolicyExplanationError(f"模型输出缺少字段：{'、'.join(missing_fields)}")
    unexpected_fields = sorted(set(value) - _REQUIRED_OUTPUT_FIELDS)
    if unexpected_fields:
        raise PolicyExplanationError(f"模型输出包含未约定字段：{'、'.join(unexpected_fields)}")

    raw_items = value["finding_explanations"]
    if not isinstance(raw_items, list):
        raise PolicyExplanationError("finding_explanations 必须是数组")

    expected_ids = [finding["finding_id"] for finding in evidence.get("findings", [])]
    seen: set[str] = set()
    parsed_items: list[TypedFindingExplanation] = []
    for item in raw_items:
        if not isinstance(item, dict):
            raise PolicyExplanationError("finding_explanations 成员必须是对象")
        missing_item_fields = sorted(_REQUIRED_ITEM_FIELDS - set(item))
        if missing_item_fields:
            raise PolicyExplanationError(f"finding 输出缺少字段：{'、'.join(missing_item_fields)}")
        unexpected_item_fields = sorted(set(item) - _REQUIRED_ITEM_FIELDS)
        if unexpected_item_fields:
            raise PolicyExplanationError(
                f"finding 输出包含未约定字段：{'、'.join(unexpected_item_fields)}"
            )
        finding_id = item["finding_id"]
        if finding_id not in expected_ids:
            raise PolicyExplanationError(f"finding_id 不存在：{finding_id}")
        if finding_id in seen:
            raise PolicyExplanationError(f"finding_id 重复：{finding_id}")
        seen.add(finding_id)
        explanation_values = item["explanation"]
        if not isinstance(explanation_values, str) or not explanation_values.strip() or len(
            explanation_values
        ) > 500:
            raise PolicyExplanationError("explanation 必须是 1–500 字的字符串")
        recommendations = _validate_strings(item["recommendations"], "recommendations", 300)
        parsed_items.append(
            TypedFindingExplanation(
                finding_id=finding_id,
                explanation=explanation_values.strip(),
                recommendations=tuple(recommendations),
            )
        )

    missing_ids = sorted(set(expected_ids) - seen)
    if missing_ids:
        raise PolicyExplanationError(f"缺少 finding 解释：{'、'.join(missing_ids)}")

    limitations = _validate_strings(value["limitations"], "limitations", 300)
    if sorted(limitations) != sorted(evidence.get("limitations", [])):
        raise PolicyExplanationError("limitations 必须逐条保留证据限制，不新增或删除")

    model_text = " ".join(
        (
            *(item.explanation for item in parsed_items),
            *(recommendation for item in parsed_items for recommendation in item.recommendations),
            *limitations,
        )
    )
    allowed_codes = {
        finding["request_code"] for finding in evidence.get("findings", []) if "request_code" in finding
    }
    mentioned_codes = set(re.findall(r"PR-[A-Z0-9-]+", model_text))
    unknown_codes = sorted(mentioned_codes - allowed_codes)
    if unknown_codes:
        raise PolicyExplanationError(f"模型引用了证据之外的申请单号：{'、'.join(unknown_codes)}")

    return TypedContractOutput(
        finding_explanations=tuple(parsed_items),
        limitations=tuple(limitations),
    )


def compose_policy_explanation(
    output: TypedContractOutput,
    evidence: dict[str, Any],
) -> PolicyExplanation:
    """由机器生成全局事实汇总，模型文本只作为单条解释内容。"""

    metrics = evidence.get("metrics", {})
    metric_names = (
        "deviation_count",
        "actual_evaluated_requests",
        "unanchored_requests",
        "unknown_anchor_pairs",
        "unverifiable_pairs",
    )
    metric_text = "，".join(
        f"{_METRIC_LABELS[name]}={metrics.get(name)}" for name in metric_names
    )
    finding_texts: list[str] = []
    for finding in evidence.get("findings", []):
        finding_id = finding.get("finding_id") or _finding_id(finding)
        labels = [*finding.get("missing_labels", []), *finding.get("extra_labels", [])]
        role_text = "、".join(labels) if labels else "无角色差异"
        decision_text = "；决策记录缺失" if finding.get("decision_available") is False else ""
        finding_texts.append(
            f"{finding_id}：{finding.get('request_code')} "
            f"{_KIND_LABELS.get(finding.get('kind'), finding.get('kind'))} {role_text}{decision_text}"
        )
    finding_summary = "；".join(finding_texts) if finding_texts else "无偏差 finding"
    summary = f"{evidence.get('headline', '')}。{metric_text}；{finding_summary}。"
    if len(summary) > 500:
        raise PolicyExplanationError("后端生成的 summary 超过 500 字")

    impact = " ".join(item.explanation for item in output.finding_explanations)
    recommendations: list[str] = []
    for item in output.finding_explanations:
        for recommendation in item.recommendations:
            if recommendation not in recommendations:
                recommendations.append(recommendation)
    return PolicyExplanation(
        summary=summary,
        impact=impact or "无单条 finding 解释。",
        recommendations=tuple(recommendations),
        limitations=tuple(evidence.get("limitations", [])),
    )


__all__ = [
    "CONTRACT_VERSION",
    "TypedContractOutput",
    "TypedFindingExplanation",
    "build_typed_contract_prompt",
    "build_typed_evidence",
    "compose_policy_explanation",
    "parse_typed_contract_output",
]
