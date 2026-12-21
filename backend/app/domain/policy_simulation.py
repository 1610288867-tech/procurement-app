"""策略变更模拟引擎（阶段 4A）。

这一层是纯 Python：输入旧版/候选版策略，输出确定性场景、双版本审批链、
变更差异和发布前问题。它不保存候选版、不改正式策略、不发事件、不调用模型。

为什么必须复用 `resolve_approval_chain`：模拟如果自己遍历 `steps`，就迟早和
提交时的真实行为漂移（加急追加、框架协议跳级、同角色去重都会被漏掉）。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal

from app.domain.approval_engine import (
    ApprovalStep,
    amount_thresholds,
    resolve_approval_chain,
)
from app.domain.rules import validate_policy

POLICY_CURRENT: Final[PolicySide] = "CURRENT"
POLICY_CANDIDATE: Final[PolicySide] = "CANDIDATE"
PolicySide = Literal["CURRENT", "CANDIDATE"]

ISSUE_POLICY_INVALID: Final[str] = "POLICY_INVALID"
ISSUE_EMPTY_CHAIN: Final[str] = "EMPTY_CHAIN"
ISSUE_ROLE_DUPLICATED: Final[str] = "ROLE_DUPLICATED"
ISSUE_STEP_UNREACHABLE: Final[str] = "STEP_UNREACHABLE"

CHANGE_ROLE_ADDED: Final[str] = "ROLE_ADDED"
CHANGE_ROLE_REMOVED: Final[str] = "ROLE_REMOVED"
CHANGE_ROLE_ORDER_CHANGED: Final[str] = "ROLE_ORDER_CHANGED"
CHANGE_ROLE_MODE_CHANGED: Final[str] = "ROLE_MODE_CHANGED"
CHANGE_CONDITION_CHANGED: Final[str] = "CONDITION_CHANGED"


@dataclass(frozen=True)
class PolicyScenario:
    """一个确定性计算点：业务标签 + 金额 + 求值上下文。"""

    key: str
    label: str
    amount_fen: int
    context: Mapping[str, Any]


@dataclass(frozen=True)
class ScenarioChainResult:
    """同一输入下，旧版与候选版各自算出的真实审批链。"""

    scenario: PolicyScenario
    current_chain: tuple[ApprovalStep, ...]
    candidate_chain: tuple[ApprovalStep, ...]


@dataclass(frozen=True)
class PolicyChange:
    """结构化差异；发布说明和 UI 不应再解析中文 detail 才能分类。"""

    kind: str
    role: str
    detail: str
    current_order: int | None = None
    candidate_order: int | None = None
    scenario_key: str | None = None


@dataclass(frozen=True)
class PolicySimulationIssue:
    """发布阻断依据。`CURRENT` 的问题也如实呈现，但不因此修改旧版。"""

    policy: PolicySide
    kind: str
    detail: str
    scenario_key: str | None = None
    role: str | None = None


@dataclass(frozen=True)
class PolicySimulationResult:
    scenario_results: tuple[ScenarioChainResult, ...]
    changes: tuple[PolicyChange, ...]
    issues: tuple[PolicySimulationIssue, ...]


def generate_threshold_scenarios(
    current_policy: Mapping[str, Any],
    candidate_policy: Mapping[str, Any],
    *,
    base_context: Mapping[str, Any] | None = None,
) -> tuple[PolicyScenario, ...]:
    """取新旧阈值的并集，对每个 T 生成 `T-1 / T / T+1`。

    0 和 1 分用于检查兜底边界；加急/框架协议变体只在任一版本声明了对应
    能力时生成 —— 候选版新引入的能力也必须被模拟出来，而不是发布后才发现。
    """
    base = dict(base_context or {})
    thresholds = amount_thresholds(current_policy, candidate_policy)
    amounts = {0, 1}
    for threshold in thresholds:
        amounts.update(value for value in (threshold - 1, threshold, threshold + 1) if value >= 0)

    has_urgency = any(
        isinstance(policy.get("urgency_extra_step"), Mapping)
        for policy in (current_policy, candidate_policy)
    )
    has_framework = any(
        bool(policy.get("skip_when_framework_contract"))
        for policy in (current_policy, candidate_policy)
    )

    contexts: list[tuple[str, str, int, Mapping[str, Any]]] = [
        ("normal", "普通", amount, {**base, "amount_fen": amount})
        for amount in sorted(amounts)
    ]
    if has_urgency:
        contexts.extend(
            ("urgent", "加急", amount, {**base, "amount_fen": amount, "urgency": "URGENT"})
            for amount in sorted(amounts)
        )
    if has_framework:
        contexts.extend(
            (
                "framework",
                "框架协议",
                amount,
                {**base, "amount_fen": amount, "framework_contract": True},
            )
            for amount in sorted(amounts)
        )

    return tuple(
        PolicyScenario(key=f"{key}@{amount}", label=label, amount_fen=amount, context=context)
        for key, label, amount, context in contexts
    )


def _policy_issues(
    side: PolicySide, policy: Mapping[str, Any]
) -> list[PolicySimulationIssue]:
    problems = validate_policy(policy)
    if not problems:
        return []
    return [
        PolicySimulationIssue(
            policy=side,
            kind=ISSUE_POLICY_INVALID,
            detail="；".join(problems),
        )
    ]


def _empty_chain_issues(
    side: PolicySide,
    policy: Mapping[str, Any],
    results: Mapping[str, tuple[ApprovalStep, ...]],
) -> list[PolicySimulationIssue]:
    return [
        PolicySimulationIssue(
            policy=side,
            kind=ISSUE_EMPTY_CHAIN,
            detail="策略在此场景算出的审批链为空（等于无人审批）",
            scenario_key=scenario_key,
        )
        for scenario_key, chain in results.items()
        if not chain
    ]


def _duplicate_role_issues(
    side: PolicySide, policy: Mapping[str, Any]
) -> list[PolicySimulationIssue]:
    roles: dict[str, list[Any]] = {}
    steps = policy.get("steps")
    if isinstance(steps, (list, tuple)):
        for step in steps:
            if isinstance(step, Mapping) and step.get("role"):
                roles.setdefault(str(step["role"]), []).append(step.get("order"))

    return [
        PolicySimulationIssue(
            policy=side,
            kind=ISSUE_ROLE_DUPLICATED,
            detail="同一角色配置了多个步骤；引擎会按角色去重，后面的步骤会静默失效",
            role=role,
        )
        for role, orders in sorted(roles.items())
        if len(orders) > 1
    ]


def _unreachable_issues(
    side: PolicySide,
    policy: Mapping[str, Any],
    results: Mapping[str, tuple[ApprovalStep, ...]],
) -> list[PolicySimulationIssue]:
    triggered = {
        (int(step.order), step.role)
        for chain in results.values()
        for step in chain
    }
    issues: list[PolicySimulationIssue] = []

    steps = policy.get("steps")
    if isinstance(steps, (list, tuple)):
        for step in steps:
            if not isinstance(step, Mapping):
                continue
            order = step.get("order")
            role = step.get("role")
            if not isinstance(order, int) or isinstance(order, bool) or not role:
                continue
            if (order, str(role)) not in triggered:
                issues.append(
                    PolicySimulationIssue(
                        policy=side,
                        kind=ISSUE_STEP_UNREACHABLE,
                        detail=f"order={order} 的 {role} 在所有模拟场景都不会触发",
                        role=str(role),
                    )
                )

    urgency = policy.get("urgency_extra_step")
    if isinstance(urgency, Mapping) and urgency.get("role"):
        order = urgency.get("order", 5)
        role = str(urgency["role"])
        # 这段判断必须在「确有加急级」的分支里：原先漏了缩进，
        # 没配加急级时会拿循环残留的 order/role（或直接 UnboundLocalError → 500）
        # 把普通步骤重复报成“加急级不可达”。
        if (
            isinstance(order, int)
            and not isinstance(order, bool)
            and (order, role) not in triggered
        ):
            issues.append(
                PolicySimulationIssue(
                    policy=side,
                    kind=ISSUE_STEP_UNREACHABLE,
                    detail=f"加急级 order={order} 的 {role} 在所有模拟场景都不会触发",
                    role=role,
                )
            )
    return issues


def _resolve_side(
    policy: Mapping[str, Any], scenarios: tuple[PolicyScenario, ...]
) -> dict[str, tuple[ApprovalStep, ...]]:
    return {
        scenario.key: tuple(resolve_approval_chain(policy, scenario.context))
        for scenario in scenarios
    }


def _raw_steps_for_role(
    policy: Mapping[str, Any], role: str
) -> tuple[Mapping[str, Any], ...]:
    steps = policy.get("steps")
    matched: list[Mapping[str, Any]] = []
    if isinstance(steps, (list, tuple)):
        matched.extend(
            step
            for step in steps
            if isinstance(step, Mapping) and str(step.get("role", "")) == role
        )

    urgency = policy.get("urgency_extra_step")
    if isinstance(urgency, Mapping) and str(urgency.get("role", "")) == role:
        matched.append(urgency)
    return tuple(sorted(matched, key=lambda step: repr(step.get("order"))))


def _condition_signature(
    policy: Mapping[str, Any], role: str
) -> tuple[str, ...]:
    """只比较 `when`；order/mode 的差异由各自的变更类型表达。"""
    return tuple(repr(step.get("when")) for step in _raw_steps_for_role(policy, role))


def _policy_changes(
    current_policy: Mapping[str, Any],
    candidate_policy: Mapping[str, Any],
    results: tuple[ScenarioChainResult, ...],
) -> tuple[PolicyChange, ...]:
    current_roles = {
        step.role
        for item in results
        for step in item.current_chain
    }
    candidate_roles = {
        step.role
        for item in results
        for step in item.candidate_chain
    }
    common_roles = sorted(current_roles & candidate_roles)
    changes: list[PolicyChange] = []

    changes.extend(
        PolicyChange(
            kind=CHANGE_ROLE_REMOVED,
            role=role,
            detail="候选版审批链不再包含该角色",
        )
        for role in sorted(current_roles - candidate_roles)
    )
    changes.extend(
        PolicyChange(
            kind=CHANGE_ROLE_ADDED,
            role=role,
            detail="候选版审批链新增该角色",
        )
        for role in sorted(candidate_roles - current_roles)
    )

    # 某个角色可以只在加急/框架协议场景里新增或消失。这里和同一金额的普通
    # 场景对照，避免把“阈值从 100 万降到 50 万”误报成角色新增/删除。
    normal_candidate_roles = {
        item.scenario.amount_fen: {step.role for step in item.candidate_chain}
        for item in results
        if item.scenario.key.startswith("normal@")
    }
    normal_current_roles = {
        item.scenario.amount_fen: {step.role for step in item.current_chain}
        for item in results
        if item.scenario.key.startswith("normal@")
    }
    for item in results:
        scenario = item.scenario
        if scenario.key.startswith("normal@"):
            continue
        current_here = {step.role for step in item.current_chain}
        candidate_here = {step.role for step in item.candidate_chain}
        candidate_normal_here = normal_candidate_roles.get(scenario.amount_fen, set())
        current_normal_here = normal_current_roles.get(scenario.amount_fen, set())
        changes.extend(
            PolicyChange(
                kind=CHANGE_ROLE_REMOVED,
                role=role,
                detail=f"{scenario.label}场景下候选版审批链不再包含该角色",
                scenario_key=scenario.key,
            )
            for role in sorted((current_here - candidate_here) & candidate_normal_here)
        )
        changes.extend(
            PolicyChange(
                kind=CHANGE_ROLE_ADDED,
                role=role,
                detail=f"{scenario.label}场景下候选版审批链新增该角色",
                scenario_key=scenario.key,
            )
            for role in sorted((candidate_here - candidate_normal_here) - current_here - current_normal_here)
        )

    for role in common_roles:
        current_orders = sorted(
            {
                step.order
                for item in results
                for step in item.current_chain
                if step.role == role
            }
        )
        candidate_orders = sorted(
            {
                step.order
                for item in results
                for step in item.candidate_chain
                if step.role == role
            }
        )
        if current_orders != candidate_orders:
            current_text = "、".join(str(order) for order in current_orders)
            candidate_text = "、".join(str(order) for order in candidate_orders)
            changes.append(
                PolicyChange(
                    kind=CHANGE_ROLE_ORDER_CHANGED,
                    role=role,
                    detail=f"审批顺序从 {current_text} 变为 {candidate_text}",
                    current_order=current_orders[0] if current_orders else None,
                    candidate_order=candidate_orders[0] if candidate_orders else None,
                )
            )

        current_modes = sorted(
            {
                step.mode
                for item in results
                for step in item.current_chain
                if step.role == role
            }
        )
        candidate_modes = sorted(
            {
                step.mode
                for item in results
                for step in item.candidate_chain
                if step.role == role
            }
        )
        if current_modes != candidate_modes:
            changes.append(
                PolicyChange(
                    kind=CHANGE_ROLE_MODE_CHANGED,
                    role=role,
                    detail=f"审批方式从 {'/'.join(current_modes)} 变为 {'/'.join(candidate_modes)}",
                )
            )

    changes.extend(
        PolicyChange(
            kind=CHANGE_CONDITION_CHANGED,
            role=role,
            detail="该角色的 when 条件发生变化；是否影响审批链见场景结果",
        )
        for role in common_roles
        if _condition_signature(current_policy, role)
        != _condition_signature(candidate_policy, role)
    )
    return tuple(changes)


def simulate_policy_change(
    current_policy: Mapping[str, Any],
    candidate_policy: Mapping[str, Any],
    *,
    base_context: Mapping[str, Any] | None = None,
) -> PolicySimulationResult:
    """计算策略变更影响。本函数无 IO、无全局状态、不修改任何输入。"""
    scenarios = generate_threshold_scenarios(
        current_policy,
        candidate_policy,
        base_context=base_context,
    )
    current_results = _resolve_side(current_policy, scenarios)
    candidate_results = _resolve_side(candidate_policy, scenarios)
    scenario_results = tuple(
        ScenarioChainResult(
            scenario=scenario,
            current_chain=current_results[scenario.key],
            candidate_chain=candidate_results[scenario.key],
        )
        for scenario in scenarios
    )

    issues = [
        *_policy_issues(POLICY_CURRENT, current_policy),
        *_policy_issues(POLICY_CANDIDATE, candidate_policy),
        *_empty_chain_issues(POLICY_CURRENT, current_policy, current_results),
        *_empty_chain_issues(POLICY_CANDIDATE, candidate_policy, candidate_results),
        *_duplicate_role_issues(POLICY_CURRENT, current_policy),
        *_duplicate_role_issues(POLICY_CANDIDATE, candidate_policy),
        *_unreachable_issues(POLICY_CURRENT, current_policy, current_results),
        *_unreachable_issues(POLICY_CANDIDATE, candidate_policy, candidate_results),
    ]

    changes = _policy_changes(current_policy, candidate_policy, scenario_results)

    return PolicySimulationResult(
        scenario_results=scenario_results,
        changes=changes,
        issues=tuple(sorted(issues, key=lambda issue: (issue.policy, issue.kind, issue.scenario_key or "", issue.role or "", issue.detail))),
    )
