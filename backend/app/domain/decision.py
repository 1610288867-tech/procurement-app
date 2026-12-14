"""决策记录的纯函数层（阶段 2）。

重放只能使用落库时的输入与策略快照；这里的函数不查任何当前表。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Any

from app.domain.approval_engine import ApprovalStep

DECISION_ENGINE_VERSION = "approval-chain@1"
POLICY_SNAPSHOT_SCHEMA_VERSION = 1


class ReplayCompatibility(StrEnum):
    """当前代码能否安全解释历史决策快照。"""

    COMPATIBLE = "COMPATIBLE"
    INCOMPATIBLE = "INCOMPATIBLE"


def decision_output(
    chain: Sequence[ApprovalStep | Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """把提交时算出的审批链规整为可重放、可比较的 JSON。"""
    output: list[dict[str, Any]] = []
    for item in chain:
        if isinstance(item, ApprovalStep):
            body: dict[str, Any] = {
                "order": int(item.order),
                "role": str(item.role),
                "mode": str(item.mode),
                "source": str(item.source),
            }
            if item.clause_key is not None:
                body["clause_key"] = str(item.clause_key)
            if item.clause_version is not None:
                body["clause_version"] = int(item.clause_version)
            output.append(body)
            continue
        output.append(
            {
                "order": int(item["order"]),
                "role": str(item["role"]),
                "mode": str(item["mode"]),
                "source": str(item.get("source", "POLICY")),
                **(
                    {"clause_key": str(item["clause_key"])}
                    if item.get("clause_key") is not None
                    else {}
                ),
                **(
                    {"clause_version": int(item["clause_version"])}
                    if item.get("clause_version") is not None
                    else {}
                ),
            }
        )
    return output


def replay_compatibility(engine_version: str) -> ReplayCompatibility:
    """引擎版本不认识时，明确降级为只看历史，而不是伪装成成功重放。"""
    return (
        ReplayCompatibility.COMPATIBLE
        if engine_version == DECISION_ENGINE_VERSION
        else ReplayCompatibility.INCOMPATIBLE
    )


def policy_snapshot_compatible(schema_version: int | None) -> bool:
    """当前代码能否解释这份策略快照的结构；未知版本只读，不猜字段含义。"""
    return schema_version == POLICY_SNAPSHOT_SCHEMA_VERSION


__all__ = [
    "DECISION_ENGINE_VERSION",
    "POLICY_SNAPSHOT_SCHEMA_VERSION",
    "ReplayCompatibility",
    "decision_output",
    "policy_snapshot_compatible",
    "replay_compatibility",
]
