"""实验 B：确定性 Coordinator 拆单，LLM Worker 只解释一条 finding。"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

from app.domain.policy_explanation import PolicyExplanationError
from scripts.policy_explanation_contract import (
    TypedContractOutput,
    TypedFindingExplanation,
    build_typed_evidence,
)

WORKER_CONTRACT_VERSION = "policy-explanation-worker@1"
_REQUIRED_FIELDS = {"finding_id", "explanation", "recommendations"}


def split_worker_findings(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    typed = build_typed_evidence(evidence)
    return [{"finding": finding} for finding in typed["findings"]]


def build_worker_prompt(packet: dict[str, Any]) -> str:
    return json.dumps(
        {
            "contract_version": WORKER_CONTRACT_VERSION,
            "machine_owned": ["summary", "impact", "global_metrics"],
            "finding": packet["finding"],
            "output_contract": {
                "finding_id": "必须原样返回证据中的 finding_id",
                "explanation": "1-500 字，只解释该 finding",
                "recommendations": ["0-300 字"],
            },
            "rules": [
                "只解释这一个 finding，不要新增申请单号、角色或数字。",
                "不要复述全局 summary、impact 或 metrics。",
                "只输出 UTF-8 JSON，不要 Markdown。",
            ],
        },
        ensure_ascii=False,
    )


def _parse_json_object(raw: str) -> dict[str, Any]:
    try:
        value = json.loads((raw or "").strip())
    except json.JSONDecodeError as exc:
        raise PolicyExplanationError(f"Worker 输出不是合法 JSON：{exc}") from exc
    if not isinstance(value, dict):
        raise PolicyExplanationError("Worker 输出必须是 JSON 对象")
    return value


def parse_worker_output(raw: str, packet: dict[str, Any]) -> TypedFindingExplanation:
    value = _parse_json_object(raw)
    missing = sorted(_REQUIRED_FIELDS - set(value))
    if missing:
        raise PolicyExplanationError(f"Worker 输出缺少字段：{'、'.join(missing)}")
    unexpected = sorted(set(value) - _REQUIRED_FIELDS)
    if unexpected:
        raise PolicyExplanationError(f"Worker 输出包含未约定字段：{'、'.join(unexpected)}")

    finding = packet["finding"]
    finding_id = value["finding_id"]
    if finding_id != finding["finding_id"]:
        raise PolicyExplanationError(f"finding_id 不存在或不匹配：{finding_id}")
    explanation = value["explanation"]
    if not isinstance(explanation, str) or not explanation.strip() or len(explanation) > 500:
        raise PolicyExplanationError("explanation 必须是 1–500 字的字符串")
    recommendations = value["recommendations"]
    if not isinstance(recommendations, list) or not all(
        isinstance(item, str) and item.strip() and len(item) <= 300 for item in recommendations
    ):
        raise PolicyExplanationError("recommendations 必须是不超过 300 字的字符串数组")
    return TypedFindingExplanation(
        finding_id=finding_id,
        explanation=explanation.strip(),
        recommendations=tuple(item.strip() for item in recommendations),
    )


Worker = Callable[[dict[str, Any]], Awaitable[tuple[str, dict[str, Any], int]]]


async def coordinate_typed_findings(
    evidence: dict[str, Any],
    worker: Worker,
) -> tuple[TypedContractOutput, list[dict[str, Any]]]:
    typed = build_typed_evidence(evidence)
    packets = [{"finding": finding} for finding in typed["findings"]]
    explanations: list[TypedFindingExplanation] = []
    call_records: list[dict[str, Any]] = []
    for packet in packets:
        raw, usage, latency_ms = await worker(packet)
        explanations.append(parse_worker_output(raw, packet))
        call_records.append(
            {
                "finding_id": packet["finding"]["finding_id"],
                "usage": usage,
                "latency_ms": latency_ms,
            }
        )
    return (
        TypedContractOutput(
            finding_explanations=tuple(explanations),
            limitations=tuple(evidence.get("limitations", [])),
        ),
        call_records,
    )


__all__ = [
    "WORKER_CONTRACT_VERSION",
    "Worker",
    "build_worker_prompt",
    "coordinate_typed_findings",
    "parse_worker_output",
    "split_worker_findings",
]
