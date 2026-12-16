"""制度变更影响分析 / 偏差解释的确定性证据卡（阶段 5A）。

偏差报告负责“实际执行与条款要求的差异”；提交时决策记录负责“当时计划链”。
这个模块把两类事实收拢成一份可解释、可测试的证据卡。

这里刻意不做三件事：

1. 不调用 LLM —— 模型只能解释下面这份结构化事实；
2. 不读取现行条款替代历史锚点 —— 未知锚点必须保留为证据缺口；
3. 不创建变更流程或审批动作 —— 结论只给建议，是否处理由人决定。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from app.domain.policy_explanation import PolicyExplanation

LIMITATION_MISSING_DECISION: Final[str] = "MISSING_DECISION_RECORD"
LIMITATION_UNANCHORED: Final[str] = "UNANCHORED_REQUESTS"
LIMITATION_UNKNOWN_ANCHOR: Final[str] = "UNKNOWN_ANCHOR_PAIRS"
LIMITATION_UNVERIFIABLE: Final[str] = "UNVERIFIABLE_CLAUSE_PAIRS"

RECOMMENDATION_MISSING_ROLE: Final[str] = (
    "核查缺失角色的候选人配置与提交时策略；确认是漏审、候选人不足，"
    "还是条款口径需要变更。不要自动补建审批任务。"
)
RECOMMENDATION_EXTRA_ROLE: Final[str] = (
    "确认多出角色是否是有意增强内控；如是，同步条款或策略口径；"
    "如否，追溯到引入该角色的策略或加急规则。"
)

_ROLE_LABELS: Final[dict[str, str]] = {
    "DEPT_MANAGER": "部门主管",
    "DEPT_HEAD": "部门负责人",
    "PROCUREMENT": "采购",
    "FINANCE": "财务",
    "GM": "总经理",
}


@dataclass(frozen=True)
class PolicyDeviationFact:
    """偏差报告里的一行，已经按申请 × 条款版本收拢。"""

    request_id: uuid.UUID
    request_code: str
    request_title: str
    clause_key: str
    clause_version: int
    kind: str
    level: str
    missing: tuple[str, ...]
    extra: tuple[str, ...]


@dataclass(frozen=True)
class PolicyDecisionFact:
    """提交时决策记录给分析用的最小事实。"""

    request_id: uuid.UUID
    policy_version: int
    engine_version: str
    planned_roles: tuple[str, ...]
    actual_roles: tuple[str, ...]
    replay_compatibility: str


@dataclass(frozen=True)
class PolicyAnalysisMetrics:
    alert_count: int
    info_count: int
    deviation_count: int
    actual_evaluated_requests: int
    unanchored_requests: int = 0
    unknown_anchor_pairs: int = 0
    unverifiable_pairs: int = 0


@dataclass(frozen=True)
class PolicyDeviationFinding:
    request_id: uuid.UUID
    request_code: str
    request_title: str
    clause_key: str
    clause_version: int
    kind: str
    level: str
    missing: tuple[str, ...]
    missing_labels: tuple[str, ...]
    extra: tuple[str, ...]
    extra_labels: tuple[str, ...]
    recommendation: str
    decision_available: bool
    policy_version: int | None
    engine_version: str | None
    planned_roles: tuple[str, ...]
    actual_roles: tuple[str, ...]
    replay_compatibility: str | None


@dataclass(frozen=True)
class PolicyDeviationAnalysis:
    scope: str
    headline: str
    metrics: PolicyAnalysisMetrics
    findings: tuple[PolicyDeviationFinding, ...]
    limitations: tuple[str, ...]


def _role_labels(roles: Sequence[str]) -> tuple[str, ...]:
    return tuple(_ROLE_LABELS.get(role, role) for role in roles)


def _recommendation(kind: str) -> str:
    return (
        RECOMMENDATION_MISSING_ROLE
        if kind == "MISSING"
        else RECOMMENDATION_EXTRA_ROLE
    )


def build_policy_deviation_analysis(
    deviations: Sequence[PolicyDeviationFact],
    decisions: Sequence[PolicyDecisionFact],
    *,
    metrics: Mapping[str, int] | None = None,
) -> PolicyDeviationAnalysis:
    """把偏差与决策事实装配成模型可解释的证据卡。

    输入顺序就是输出顺序：偏差报告已按严重度和单号排序，这里不重新发明排序。
    决策记录只按 `request_id` 精确关联；找不到就显式标记证据缺口。
    """
    extras = metrics or {}
    decisions_by_request = {item.request_id: item for item in decisions}
    findings: list[PolicyDeviationFinding] = []
    missing_decision_count = 0

    for fact in deviations:
        decision = decisions_by_request.get(fact.request_id)
        if decision is None:
            missing_decision_count += 1
        findings.append(
            PolicyDeviationFinding(
                request_id=fact.request_id,
                request_code=fact.request_code,
                request_title=fact.request_title,
                clause_key=fact.clause_key,
                clause_version=fact.clause_version,
                kind=fact.kind,
                level=fact.level,
                missing=fact.missing,
                missing_labels=_role_labels(fact.missing),
                extra=fact.extra,
                extra_labels=_role_labels(fact.extra),
                recommendation=_recommendation(fact.kind),
                decision_available=decision is not None,
                policy_version=decision.policy_version if decision else None,
                engine_version=decision.engine_version if decision else None,
                planned_roles=(
                    _role_labels(decision.planned_roles) if decision else ()
                ),
                actual_roles=(
                    _role_labels(decision.actual_roles) if decision else ()
                ),
                replay_compatibility=(
                    decision.replay_compatibility if decision else None
                ),
            )
        )

    alert_count = sum(1 for fact in deviations if fact.level == "ALERT")
    info_count = sum(1 for fact in deviations if fact.level == "INFO")
    analysis_metrics = PolicyAnalysisMetrics(
        alert_count=alert_count,
        info_count=info_count,
        deviation_count=len(deviations),
        actual_evaluated_requests=int(
            extras.get("actual_evaluated_requests", len({fact.request_id for fact in deviations}))
        ),
        unanchored_requests=int(extras.get("unanchored_requests", 0)),
        unknown_anchor_pairs=int(extras.get("unknown_anchor_pairs", 0)),
        unverifiable_pairs=int(extras.get("unverifiable_pairs", 0)),
    )

    limitations: list[str] = []
    if missing_decision_count:
        limitations.append(LIMITATION_MISSING_DECISION)
    if analysis_metrics.unanchored_requests:
        limitations.append(LIMITATION_UNANCHORED)
    if analysis_metrics.unknown_anchor_pairs:
        limitations.append(LIMITATION_UNKNOWN_ANCHOR)
    if analysis_metrics.unverifiable_pairs:
        limitations.append(LIMITATION_UNVERIFIABLE)
    # 这条永远保留：0 条偏差只说明样本内没有差异，不是全局合规结论。
    limitations.append("不能把 0 条偏差解释为全局合规")

    headline = (
        f"{alert_count} 条缺级告警，{info_count} 条多级记录；"
        f"覆盖 {analysis_metrics.actual_evaluated_requests} 笔申请"
    )
    return PolicyDeviationAnalysis(
        scope="CURRENT_POLICY_DEVIATIONS",
        headline=headline,
        metrics=analysis_metrics,
        findings=tuple(findings),
        limitations=tuple(limitations),
    )


def build_deterministic_policy_explanation(
    analysis: PolicyDeviationAnalysis,
) -> PolicyExplanation:
    """只复述证据卡已有字段；不调用模型，也不新增数字、单号或角色。"""
    codes = [finding.request_code for finding in analysis.findings]
    code_clause = "、".join(codes) if codes else "无偏差单据"
    alert_findings = [
        finding for finding in analysis.findings if finding.level == "ALERT"
    ]
    info_findings = [
        finding for finding in analysis.findings if finding.level == "INFO"
    ]

    impact_parts = [f"缺级告警 {len(alert_findings)} 条"]
    if alert_findings:
        impact_parts.append(
            "涉及 " + "、".join(finding.request_code for finding in alert_findings)
        )
    impact_parts.append(f"多级记录 {len(info_findings)} 条")
    if info_findings:
        impact_parts.append(
            "涉及 " + "、".join(finding.request_code for finding in info_findings)
        )

    recommendations = list(
        dict.fromkeys(finding.recommendation for finding in analysis.findings)
    )
    if not recommendations:
        recommendations.append("当前没有偏差单据；继续按现有审批记录复核。")

    return PolicyExplanation(
        summary=f"{analysis.headline}；单据：{code_clause}。",
        impact="；".join(impact_parts) + "。",
        recommendations=tuple(recommendations),
        limitations=tuple(analysis.limitations),
    )


__all__ = [
    "LIMITATION_MISSING_DECISION",
    "LIMITATION_UNANCHORED",
    "LIMITATION_UNKNOWN_ANCHOR",
    "LIMITATION_UNVERIFIABLE",
    "PolicyAnalysisMetrics",
    "PolicyDecisionFact",
    "PolicyDeviationAnalysis",
    "PolicyDeviationFact",
    "PolicyDeviationFinding",
    "build_deterministic_policy_explanation",
    "RECOMMENDATION_EXTRA_ROLE",
    "RECOMMENDATION_MISSING_ROLE",
    "build_policy_deviation_analysis",
]
