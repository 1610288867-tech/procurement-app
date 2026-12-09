"""阶段 1/2 的纯函数语义：核查强度传导、决策重放与兼容性。

这些测试不连数据库。Hypothesis 用来覆盖随机阈值组合，
避免只钉住手写的几个金额。
"""

from __future__ import annotations

from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from app.domain.clause import (
    MODE_EXACT,
    MODE_NONE,
    MODE_PROBE,
    ClauseSpec,
    check_clause,
    classify_coverage,
)
from app.domain.decision import (
    DECISION_ENGINE_VERSION,
    ReplayCompatibility,
    decision_output,
    replay_compatibility,
)

POLICY: dict[str, Any] = {
    "steps": [
        {
            "order": 10,
            "role": "GM",
            "mode": "SINGLE",
            "when": {"gte": ["amount_fen", 0]},
        }
    ],
    "skip_when_framework_contract": False,
}


@given(threshold=st.integers(min_value=1, max_value=10_000_000))
def test_exact_mode_is_propagated_from_clause_check_to_coverage(threshold: int) -> None:
    """金额下界条款必须保持 EXACT，不能在汇总时弱化成普通探测。"""
    spec = ClauseSpec(
        clause_key="EXACT-1",
        required_roles=("GM",),
        condition={"gte": ["amount_fen", threshold]},
        confirmed=True,
    )
    check = check_clause(POLICY, spec)
    item = classify_coverage(spec, [("CAT", POLICY)])

    assert check.mode == MODE_EXACT
    assert item.mode == MODE_EXACT
    assert item.probed_fen == check.probed_fen


def test_probe_and_none_modes_are_not_flattened() -> None:
    """IN 条款只能给弱结论 PROBE；无角色条款必须明确 NONE。"""
    probe_spec = ClauseSpec(
        clause_key="PROBE-1",
        required_roles=("GM",),
        condition={"in": ["amount_fen", [100]]},
        confirmed=True,
    )
    none_spec = ClauseSpec(
        clause_key="NONE-1",
        required_roles=(),
        condition={"gte": ["amount_fen", 0]},
        confirmed=True,
    )

    assert classify_coverage(probe_spec, [("CAT", POLICY)]).mode == MODE_PROBE
    assert classify_coverage(none_spec, [("CAT", POLICY)]).mode == MODE_NONE


def step(role: str, order: int = 10) -> dict[str, Any]:
    return {
        "order": order,
        "role": role,
        "mode": "SINGLE",
        "source": "POLICY",
        "clause_key": "RULE-1",
        "clause_version": 1,
    }


def test_decision_output_preserves_snapshot_semantics() -> None:
    chain = [
        {"order": 10, "role": "DEPT_MANAGER", "mode": "SINGLE", "source": "POLICY"},
        {"order": 20, "role": "FINANCE", "mode": "SINGLE", "source": "POLICY"},
    ]
    body = decision_output(chain)

    assert body == [
        {"order": 10, "role": "DEPT_MANAGER", "mode": "SINGLE", "source": "POLICY"},
        {"order": 20, "role": "FINANCE", "mode": "SINGLE", "source": "POLICY"},
    ]


def test_replay_compatibility_only_for_the_current_engine() -> None:
    assert replay_compatibility(DECISION_ENGINE_VERSION) is ReplayCompatibility.COMPATIBLE
    assert replay_compatibility("unknown-engine@999") is ReplayCompatibility.INCOMPATIBLE
