"""偏差解释默认必须由确定性证据卡生成（plan3 阶段 1.2）。"""

from __future__ import annotations

import uuid

from app.domain.policy_analysis import (
    PolicyAnalysisMetrics,
    PolicyDeviationAnalysis,
    PolicyDeviationFinding,
    build_deterministic_policy_explanation,
)


def _finding(code: str, *, level: str, recommendation: str) -> PolicyDeviationFinding:
    return PolicyDeviationFinding(
        request_id=uuid.uuid4(),
        request_code=code,
        request_title=f"{code} 标题",
        clause_key="CLAUSE",
        clause_version=1,
        kind="MISSING" if level == "ALERT" else "EXTRA",
        level=level,
        missing=("GM",) if level == "ALERT" else (),
        missing_labels=("总经理",) if level == "ALERT" else (),
        extra=("DEPT_HEAD",) if level == "INFO" else (),
        extra_labels=("部门负责人",) if level == "INFO" else (),
        recommendation=recommendation,
        decision_available=True,
        policy_version=1,
        engine_version="v1",
        planned_roles=("DEPT_MANAGER",),
        actual_roles=("DEPT_MANAGER",),
        replay_compatibility="EXACT",
    )


def test_explanation_contains_only_analysis_facts() -> None:
    finding = _finding("PR-2026-TEST", level="ALERT", recommendation="核查 GM。")
    analysis = PolicyDeviationAnalysis(
        scope="CURRENT_POLICY_DEVIATIONS",
        headline="1 条缺级告警，0 条多级记录；覆盖 1 笔申请",
        metrics=PolicyAnalysisMetrics(
            alert_count=1, info_count=0, deviation_count=1, actual_evaluated_requests=1
        ),
        findings=(finding,),
        limitations=("不能把 0 条偏差解释为全局合规",),
    )

    explanation = build_deterministic_policy_explanation(analysis)

    assert explanation.summary.startswith("1 条缺级告警")
    assert "PR-2026-TEST" in explanation.summary
    assert "缺级告警 1 条" in explanation.impact
    assert explanation.recommendations == ("核查 GM。",)
    assert explanation.limitations == analysis.limitations
