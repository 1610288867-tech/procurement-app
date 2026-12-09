"""策略变更模拟引擎（阶段 4A）的纯函数测试。

只测 domain：不连数据库、不发 HTTP、不写正式策略。模拟结果必须能让
管理员在发布前看到“谁会被新增/删除、顺序和条件改了什么、哪条场景会算错”。
"""

import copy

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.domain.approval_engine import ApprovalStep
from app.domain.policy_simulation import (
    CHANGE_CONDITION_CHANGED,
    CHANGE_ROLE_ADDED,
    CHANGE_ROLE_MODE_CHANGED,
    CHANGE_ROLE_ORDER_CHANGED,
    CHANGE_ROLE_REMOVED,
    ISSUE_EMPTY_CHAIN,
    ISSUE_POLICY_INVALID,
    ISSUE_ROLE_DUPLICATED,
    ISSUE_STEP_UNREACHABLE,
    generate_threshold_scenarios,
    simulate_policy_change,
)

pytestmark = pytest.mark.unit


CURRENT_POLICY: dict = {
    "steps": [
        {
            "order": 10,
            "role": "DEPT_MANAGER",
            "mode": "SINGLE",
            "when": {"gte": ["amount_fen", 0]},
            "clause_key": "RULE-APPROVE",
            "clause_version": 1,
        },
        {
            "order": 20,
            "role": "DEPT_HEAD",
            "mode": "SINGLE",
            "when": {"gte": ["amount_fen", 1_000_000]},
        },
    ],
    "urgency_extra_step": {
        "order": 5,
        "role": "PROCUREMENT",
        "mode": "SINGLE",
        "when": {"eq": ["urgency", "URGENT"]},
    },
}

CANDIDATE_POLICY: dict = {
    **CURRENT_POLICY,
    "steps": [
        CURRENT_POLICY["steps"][0],
        {
            **CURRENT_POLICY["steps"][1],
            "order": 25,
            "mode": "ALL",
            "when": {"gte": ["amount_fen", 500_000]},
            "clause_key": "RULE-APPROVE",
            "clause_version": 2,
        },
    ],
    "skip_when_framework_contract": True,
}


def test_threshold_scenarios_use_the_union_of_both_policies() -> None:
    """候选版新增 50 万门槛、旧版已有 100 万门槛：两个阈值都要出三点场景。"""
    scenarios = generate_threshold_scenarios(CURRENT_POLICY, CANDIDATE_POLICY)
    normal_amounts = [item.amount_fen for item in scenarios if item.key.startswith("normal@")]

    assert normal_amounts == [0, 1, 499_999, 500_000, 500_001, 999_999, 1_000_000, 1_000_001]
    assert any(item.key.startswith("urgent@") for item in scenarios)
    assert any(item.key.startswith("framework@") for item in scenarios)


def test_one_million_to_half_million_change_is_located_at_the_new_boundary() -> None:
    """验收场景：总经理/负责人门槛 100 万改 50 万时，差异必须落在 50 万边界。"""
    result = simulate_policy_change(CURRENT_POLICY, CANDIDATE_POLICY)

    before = next(
        item
        for item in result.scenario_results
        if item.scenario.key == "urgent@499999"
    )
    at = next(
        item
        for item in result.scenario_results
        if item.scenario.key == "urgent@500000"
    )

    assert [step.role for step in before.current_chain] == ["PROCUREMENT", "DEPT_MANAGER"]
    assert [step.role for step in before.candidate_chain] == ["PROCUREMENT", "DEPT_MANAGER"]
    assert [step.role for step in at.current_chain] == ["PROCUREMENT", "DEPT_MANAGER"]
    assert [step.role for step in at.candidate_chain] == [
        "PROCUREMENT",
        "DEPT_MANAGER",
        "DEPT_HEAD",
    ]

    kinds = {change.kind for change in result.changes}
    assert {
        CHANGE_ROLE_ORDER_CHANGED,
        CHANGE_ROLE_MODE_CHANGED,
        CHANGE_CONDITION_CHANGED,
    } <= kinds
    assert CHANGE_ROLE_ADDED not in kinds
    assert CHANGE_ROLE_REMOVED not in kinds


def test_added_and_removed_roles_are_reported_separately() -> None:
    """新增和删除不是同一个“角色变化”：发布说明必须能分别列出。"""
    current = {
        "steps": [
            {"order": 10, "role": "DEPT_MANAGER", "mode": "SINGLE", "when": {"gte": ["amount_fen", 0]}},
            {"order": 20, "role": "FINANCE", "mode": "SINGLE", "when": {"gte": ["amount_fen", 0]}},
        ]
    }
    candidate = {
        "steps": [
            {"order": 10, "role": "DEPT_MANAGER", "mode": "SINGLE", "when": {"gte": ["amount_fen", 0]}},
            {"order": 20, "role": "GM", "mode": "SINGLE", "when": {"gte": ["amount_fen", 0]}},
        ]
    }
    result = simulate_policy_change(current, candidate)

    assert {change.role for change in result.changes if change.kind == CHANGE_ROLE_ADDED} == {"GM"}
    assert {change.role for change in result.changes if change.kind == CHANGE_ROLE_REMOVED} == {"FINANCE"}


def test_framework_context_can_remove_a_role_only_in_that_scenario() -> None:
    """框架协议只影响声明开关后的场景；不能把普通场景也伪装成少了采购级。"""
    current = {
        "steps": [
            {"order": 10, "role": "DEPT_MANAGER", "mode": "SINGLE", "when": {"gte": ["amount_fen", 0]}},
            {"order": 20, "role": "PROCUREMENT", "mode": "SINGLE", "when": {"gte": ["amount_fen", 0]}},
        ],
    }
    candidate = {**current, "skip_when_framework_contract": True}
    result = simulate_policy_change(current, candidate)
    normal = next(item for item in result.scenario_results if item.scenario.key.startswith("normal@"))
    framework = next(
        item
        for item in result.scenario_results
        if item.scenario.key.startswith("framework@") and item.scenario.amount_fen == 1
    )

    assert "PROCUREMENT" in {step.role for step in normal.candidate_chain}
    assert "PROCUREMENT" not in {step.role for step in framework.candidate_chain}
    assert any(change.kind == CHANGE_ROLE_REMOVED for change in result.changes)


def test_empty_candidate_chain_and_unreachable_step_are_classified() -> None:
    """不会抛错但会静默降级的策略，必须进入发布阻断用的 issue 列表。"""
    candidate = {
        "steps": [
            {
                "order": 20,
                "role": "GM",
                "mode": "SINGLE",
                "when": {
                    "all": [
                        {"gte": ["amount_fen", 1_000_000]},
                        {"lt": ["amount_fen", 999_999]},
                    ]
                },
            },
        ]
    }
    result = simulate_policy_change(CURRENT_POLICY, candidate)
    kinds = {issue.kind for issue in result.issues}

    assert ISSUE_POLICY_INVALID in kinds
    assert ISSUE_EMPTY_CHAIN in kinds
    assert ISSUE_STEP_UNREACHABLE in kinds


def test_duplicate_role_is_classified_for_the_changed_policy() -> None:
    candidate = {
        "steps": [
            {"order": 10, "role": "DEPT_MANAGER", "mode": "SINGLE", "when": {"gte": ["amount_fen", 0]}},
            {"order": 20, "role": "DEPT_MANAGER", "mode": "SINGLE", "when": {"gte": ["amount_fen", 100]}},
        ]
    }
    result = simulate_policy_change(CURRENT_POLICY, candidate)

    assert any(
        issue.kind == ISSUE_ROLE_DUPLICATED and issue.policy == "CANDIDATE" and issue.role == "DEPT_MANAGER"
        for issue in result.issues
    )


def test_invalid_candidate_policy_is_reported_without_overwriting_current_issues() -> None:
    candidate = {"steps": [{"order": 10, "role": "DEPT_MANAGER", "when": {"gte": ["amount", 0]}}]}
    result = simulate_policy_change(CURRENT_POLICY, candidate)

    assert any(issue.policy == "CURRENT" and issue.kind == ISSUE_EMPTY_CHAIN for issue in result.issues) is False
    assert any(issue.policy == "CANDIDATE" and issue.kind == ISSUE_POLICY_INVALID for issue in result.issues)


def test_simulation_is_read_only_for_both_policies_and_context() -> None:
    """模拟可重复执行，但不改策略、不改上下文 —— 这是发布前安全性的第一道证据。"""
    current = copy.deepcopy(CURRENT_POLICY)
    candidate = copy.deepcopy(CANDIDATE_POLICY)
    context = {"department_id": "dept-1"}
    context_snapshot = copy.deepcopy(context)

    first = simulate_policy_change(current, candidate, base_context=context)
    second = simulate_policy_change(current, candidate, base_context=context)

    assert current == copy.deepcopy(CURRENT_POLICY)
    assert candidate == copy.deepcopy(CANDIDATE_POLICY)
    assert context == context_snapshot
    assert first == second


@given(
    threshold=st.integers(min_value=1, max_value=10_000_000),
    candidate_threshold=st.integers(min_value=1, max_value=10_000_000),
)
def test_monotonic_threshold_change_never_mutates_policies(threshold: int, candidate_threshold: int) -> None:
    """任意合法阈值组合下，模拟都保持纯函数性质。"""
    current = {
        "steps": [
            {"order": 10, "role": "DEPT_MANAGER", "mode": "SINGLE", "when": {"gte": ["amount_fen", 0]}},
            {"order": 20, "role": "DEPT_HEAD", "mode": "SINGLE", "when": {"gte": ["amount_fen", threshold]}},
        ]
    }
    candidate = {
        "steps": [
            {"order": 10, "role": "DEPT_MANAGER", "mode": "SINGLE", "when": {"gte": ["amount_fen", 0]}},
            {"order": 20, "role": "DEPT_HEAD", "mode": "SINGLE", "when": {"gte": ["amount_fen", candidate_threshold]}},
        ]
    }
    current_snapshot = copy.deepcopy(current)
    candidate_snapshot = copy.deepcopy(candidate)

    result = simulate_policy_change(current, candidate)

    assert current == current_snapshot
    assert candidate == candidate_snapshot
    assert all(isinstance(step, ApprovalStep) for item in result.scenario_results for step in item.current_chain)
