"""阶段 5A：制度变更影响分析 / 偏差解释的确定性证据卡。

这一层只做事实收口：偏差报告说明“实际执行与条款的差异”，决策记录说明
“提交时为什么生成这条链”。模型只能解释这份证据，不能补造事实。
"""

import uuid

import pytest

from app.domain.policy_analysis import (
    LIMITATION_MISSING_DECISION,
    LIMITATION_UNANCHORED,
    LIMITATION_UNKNOWN_ANCHOR,
    LIMITATION_UNVERIFIABLE,
    RECOMMENDATION_EXTRA_ROLE,
    RECOMMENDATION_MISSING_ROLE,
    PolicyDecisionFact,
    PolicyDeviationFact,
    build_policy_deviation_analysis,
)

pytestmark = pytest.mark.unit


def _fact(
    *,
    kind: str = "MISSING",
    level: str = "ALERT",
    missing: tuple[str, ...] = ("FINANCE",),
    extra: tuple[str, ...] = (),
) -> PolicyDeviationFact:
    return PolicyDeviationFact(
        request_id=uuid.UUID("00000000-0000-4000-8000-000000000001"),
        request_code="PR-2026-A",
        request_title="测试申请",
        clause_key="RULE-APPROVE",
        clause_version=1,
        kind=kind,
        level=level,
        missing=missing,
        extra=extra,
    )


def test_analysis_preserves_alert_and_info_findings() -> None:
    alert = _fact()
    info = PolicyDeviationFact(
        request_id=uuid.UUID("00000000-0000-4000-8000-000000000002"),
        request_code="PR-2026-B",
        request_title="多级申请",
        clause_key="RULE-APPROVE",
        clause_version=1,
        kind="EXTRA",
        level="INFO",
        missing=(),
        extra=("DEPT_HEAD",),
    )
    decision = PolicyDecisionFact(
        request_id=info.request_id,
        policy_version=4,
        engine_version="approval-chain@1",
        planned_roles=("DEPT_MANAGER",),
        actual_roles=("DEPT_MANAGER", "DEPT_HEAD"),
        replay_compatibility="COMPATIBLE",
    )

    result = build_policy_deviation_analysis([alert, info], [decision])

    assert result.metrics.alert_count == 1
    assert result.metrics.info_count == 1
    assert [finding.request_code for finding in result.findings] == ["PR-2026-A", "PR-2026-B"]
    assert result.findings[0].recommendation == RECOMMENDATION_MISSING_ROLE
    assert result.findings[1].recommendation == RECOMMENDATION_EXTRA_ROLE
    assert result.findings[1].decision_available is True
    assert result.findings[1].planned_roles == ("部门主管",)
    assert result.findings[1].actual_roles == ("部门主管", "部门负责人")
    assert result.findings[1].replay_compatibility == "COMPATIBLE"


def test_zero_findings_do_not_claim_global_compliance() -> None:
    result = build_policy_deviation_analysis([], [])

    assert result.metrics.alert_count == 0
    assert result.metrics.info_count == 0
    assert result.findings == ()
    assert "不能把 0 条偏差解释为全局合规" in result.limitations


def test_zero_findings_preserve_reported_evaluated_requests() -> None:
    result = build_policy_deviation_analysis(
        [], [], metrics={"actual_evaluated_requests": 5}
    )

    assert result.metrics.actual_evaluated_requests == 5


def test_limitations_list_evidence_gaps_without_guessing() -> None:
    alert = _fact()
    other = PolicyDeviationFact(
        request_id=uuid.UUID("00000000-0000-4000-8000-000000000003"),
        request_code="PR-2026-C",
        request_title="无决策记录",
        clause_key="RULE-NEW",
        clause_version=2,
        kind="MISSING",
        level="ALERT",
        missing=("GM",),
        extra=(),
    )
    decision = PolicyDecisionFact(
        request_id=alert.request_id,
        policy_version=2,
        engine_version="approval-chain@1",
        planned_roles=("DEPT_MANAGER", "FINANCE"),
        actual_roles=("DEPT_MANAGER",),
        replay_compatibility="COMPATIBLE",
    )

    result = build_policy_deviation_analysis(
        [alert, other],
        [decision],
        metrics={
            "unanchored_requests": 3,
            "unknown_anchor_pairs": 2,
            "unverifiable_pairs": 1,
        },
    )

    assert result.metrics.actual_evaluated_requests == 2
    assert LIMITATION_MISSING_DECISION in result.limitations
    assert LIMITATION_UNANCHORED in result.limitations
    assert LIMITATION_UNKNOWN_ANCHOR in result.limitations
    assert LIMITATION_UNVERIFIABLE in result.limitations
    missing_decision = result.findings[1]
    assert missing_decision.decision_available is False
    assert missing_decision.policy_version is None


def test_unknown_role_stays_as_raw_code() -> None:
    fact = _fact(missing=("NEW_ROLE",))
    result = build_policy_deviation_analysis([fact], [])

    assert result.findings[0].missing == ("NEW_ROLE",)
    assert result.findings[0].recommendation == RECOMMENDATION_MISSING_ROLE
