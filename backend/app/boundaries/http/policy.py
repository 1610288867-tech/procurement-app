"""A′ 闭环的管理员接口（M15）：覆盖矩阵、偏差报告、条款确认。

挂在 `/api/v1/admin` 下并**整组 ADMIN**：这三样都是"看内控有没有漏洞"的视角，
不给申请人/审批人看 —— 它们会直接暴露"哪条制度没落到策略上"，
那是管理员要修的东西，不是普通用户的行动依据。

为什么单独一个文件而不是塞进 `admin.py`：`admin.py` 管的是主数据 CRUD，
这里管的是**制度与策略的对账**，两者变的原因不同（一个跟业务主数据变，一个跟 A′ 变）。
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal, cast

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.coordinators.policy_audit import (
    ClauseRow,
    CoverageRow,
    DeviationReport,
    ExplanationChatModel,
    PolicyAuditCoordinator,
)
from app.boundaries.deps import CurrentUser, require_roles
from app.config import get_settings
from app.database import get_session
from app.domain.enums import DeviationKind, DeviationLevel, PolicyCoverageStatus
from app.domain.permissions import ROLE_ADMIN
from app.domain.policy_explanation import PolicyExplanationError
from app.errors import BusinessError
from app.infrastructure.chat_models import OpenAiCompatibleChat
from app.infrastructure.llamacpp_runtime import (
    SettingsLlamaCppChat,
)
from app.infrastructure.repositories.approval_repo import ApprovalRepository
from app.infrastructure.repositories.catalog_repo import CatalogRepository
from app.infrastructure.repositories.clause_repo import ClauseRepository
from app.infrastructure.repositories.decision_repo import DecisionRepository
from app.infrastructure.repositories.policy_deviation_repo import (
    PolicyDeviationSnapshotRepository,
)
from app.infrastructure.resilient_chat import wrap_if_remote

router = APIRouter(
    prefix="/api/v1/admin",
    tags=["管理员·制度对账"],
    dependencies=[Depends(require_roles(ROLE_ADMIN))],
)

SessionDep = Annotated[AsyncSession, Depends(get_session)]

ClauseCheckMode = Literal["EXACT", "PROBE", "NONE"]


def policy_chat_model() -> ExplanationChatModel | None:
    settings = get_settings()
    if (
        settings.knowledge_llm_provider == "llamacpp"
        and settings.knowledge_llm_model
    ):
        return cast(ExplanationChatModel, SettingsLlamaCppChat(settings))
    if (
        settings.knowledge_llm_base_url
        and settings.knowledge_llm_api_key
        and settings.knowledge_llm_model
    ):
        return cast(
            ExplanationChatModel,
            wrap_if_remote(
                OpenAiCompatibleChat(
                    base_url=settings.knowledge_llm_base_url,
                    api_key=settings.knowledge_llm_api_key,
                    model=settings.knowledge_llm_model,
                ),
                breaker=None,
            ),
        )
    return None


def policy_audit_coordinator(session: AsyncSession) -> PolicyAuditCoordinator:
    chat_model = policy_chat_model()
    return PolicyAuditCoordinator(
        clauses=ClauseRepository(session),
        catalog=CatalogRepository(session),
        approvals=ApprovalRepository(session),
        decisions=DecisionRepository(session),
        chat_model=cast(ExplanationChatModel, chat_model),
        snapshots=PolicyDeviationSnapshotRepository(session),
        uow=session,
    )


# ------------------------------------------------------------------ 响应


class CoverageGapOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    policy_code: str
    detail: str


class CoverageRowOut(BaseModel):
    clause_key: str
    #: EXACT（条款阈值穷尽探测）/ PROBE（固定探针弱结论）/ NONE（不可核查）
    mode: ClauseCheckMode
    version: int
    requirement: str
    source_quote: str
    #: IMPLEMENTED / UNVERIFIABLE / GAP
    status: PolicyCoverageStatus
    #: UNVERIFIABLE 的原因原文（**必须带出来**：没有原因的"不可核查"等于没说）
    reason: str | None = None
    probed_fen: list[int] = Field(default_factory=list)
    gaps: list[CoverageGapOut] = Field(default_factory=list)


class CoverageOut(BaseModel):
    """覆盖矩阵。三类计数单独给：界面顶部要能一眼看出各自多少条。"""

    rows: list[CoverageRowOut]
    implemented: int
    unverifiable: int
    gap: int


class DeviationRowOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    request_id: uuid.UUID
    request_code: str
    request_title: str
    clause_key: str
    clause_version: int
    #: MISSING / EXTRA
    kind: DeviationKind
    #: ALERT / INFO
    level: DeviationLevel
    missing: tuple[str, ...] = ()
    extra: tuple[str, ...] = ()


class DeviationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    rows: list[DeviationRowOut]
    alert_count: int
    info_count: int
    anchored_requests: int
    actual_evaluated_requests: int
    match_count: int
    unknown_anchor_pairs: int
    unanchored_requests: int
    unverifiable_pairs: int


class PolicyAnalysisMetricsOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    alert_count: int
    info_count: int
    deviation_count: int
    actual_evaluated_requests: int
    unanchored_requests: int
    unknown_anchor_pairs: int
    unverifiable_pairs: int


class PolicyDeviationFindingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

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


class PolicyDeviationAnalysisOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    scope: str
    headline: str
    metrics: PolicyAnalysisMetricsOut
    findings: list[PolicyDeviationFindingOut]
    limitations: tuple[str, ...]


class PolicyExplanationOut(BaseModel):
    summary: str
    impact: str
    recommendations: tuple[str, ...]
    limitations: tuple[str, ...]


class PolicyExplanationUsageOut(BaseModel):
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    model: str | None = None


class PolicyDeviationExplanationOut(BaseModel):
    analysis: PolicyDeviationAnalysisOut
    explanation: PolicyExplanationOut
    model_name: str
    used_model: bool
    usage: PolicyExplanationUsageOut


class PolicyDeviationReadModelOut(BaseModel):
    source_event_id: uuid.UUID
    source_event_seq: int
    source_event_type: str
    payload: dict[str, Any]
    refreshed_at: str | None = None


class ClauseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    clause_key: str
    version: int
    requirement: str
    source_quote: str
    required_roles: tuple[str, ...]
    condition: dict
    testable: bool
    testable_reason: str | None = None
    confirmed: bool
    confirmed_at: str | None = None
    effective_from: str
    effective_to: str | None = None
    created_at: str


class ClauseListOut(BaseModel):
    rows: list[ClauseOut]
    #: 还没人确认的候选数 —— 确认页要能说"还剩几条等你"
    pending: int


def _iso(value: object) -> str | None:
    return value.isoformat() if hasattr(value, "isoformat") else None


def _clause_out(row: ClauseRow) -> ClauseOut:
    return ClauseOut(
        id=row.id,
        clause_key=row.clause_key,
        version=row.version,
        requirement=row.requirement,
        source_quote=row.source_quote,
        required_roles=row.required_roles,
        condition=row.condition,
        testable=row.testable,
        testable_reason=row.testable_reason,
        confirmed=row.confirmed,
        confirmed_at=_iso(row.confirmed_at),
        effective_from=_iso(row.effective_from) or "",
        effective_to=_iso(row.effective_to),
        created_at=_iso(row.created_at) or "",
    )


def _coverage_out(rows: list[CoverageRow]) -> CoverageOut:
    return CoverageOut(
        rows=[
            CoverageRowOut(
                clause_key=row.clause_key,
                mode=cast(ClauseCheckMode, row.mode),
                version=row.version,
                requirement=row.requirement,
                source_quote=row.source_quote,
                status=PolicyCoverageStatus(row.status),
                reason=row.reason,
                probed_fen=list(row.probed_fen),
                gaps=[
                    CoverageGapOut(policy_code=code, detail=detail)
                    for code, detail in row.gaps
                ],
            )
            for row in rows
        ],
        implemented=sum(1 for row in rows if row.status == "IMPLEMENTED"),
        unverifiable=sum(1 for row in rows if row.status == "UNVERIFIABLE"),
        gap=sum(1 for row in rows if row.status == "GAP"),
    )


def _deviation_out(report: DeviationReport) -> DeviationOut:
    return DeviationOut(
        rows=[DeviationRowOut.model_validate(row) for row in report.rows],
        alert_count=report.alert_count,
        info_count=report.info_count,
        anchored_requests=report.anchored_requests,
        actual_evaluated_requests=report.actual_evaluated_requests,
        match_count=report.match_count,
        unknown_anchor_pairs=report.unknown_anchor_pairs,
        unanchored_requests=report.unanchored_requests,
        unverifiable_pairs=report.unverifiable_pairs,
    )


# ------------------------------------------------------------------ 路由


@router.get("/policy/coverage", response_model=CoverageOut)
async def get_policy_coverage(session: SessionDep) -> CoverageOut:
    """**哪条制度没落到策略上**：已实现 / 不可机械核查（带原因）/ 缺口。"""
    rows = list(await policy_audit_coordinator(session).coverage())
    return _coverage_out(rows)


@router.get("/policy/deviations", response_model=DeviationOut)
async def get_policy_deviations(session: SessionDep) -> DeviationOut:
    """已发生审批 vs 条款：缺级告警（ALERT）、多级只记录（INFO）。"""
    return _deviation_out(await policy_audit_coordinator(session).deviations())


@router.get(
    "/policy/deviations/analysis",
    response_model=PolicyDeviationAnalysisOut,
)
async def get_policy_deviation_analysis(session: SessionDep) -> PolicyDeviationAnalysisOut:
    """偏差解释前的确定性证据卡；LLM 只能解释这里的事实。"""
    return PolicyDeviationAnalysisOut.model_validate(
        await policy_audit_coordinator(session).deviation_analysis()
    )


@router.get(
    "/policy/deviations/read-model",
    response_model=PolicyDeviationReadModelOut | None,
)
async def get_policy_deviation_read_model(
    session: SessionDep,
) -> PolicyDeviationReadModelOut | None:
    """最近一次审批事件刷新的确定性偏差证据卡；没有投影时返回 null。"""

    row = await policy_audit_coordinator(session).snapshot()
    if row is None:
        return None
    return PolicyDeviationReadModelOut(
        source_event_id=row.source_event_id,
        source_event_seq=int(row.source_event_seq),
        source_event_type=row.source_event_type,
        payload=dict(row.payload),
        refreshed_at=_iso(row.refreshed_at),
    )


@router.post("/policy/deviations/explain", response_model=PolicyDeviationExplanationOut)
async def explain_policy_deviations(
    session: SessionDep,
    expression: Annotated[Literal["deterministic", "llm"], Query()] = "deterministic",
) -> PolicyDeviationExplanationOut:
    """默认只复述确定性事实；`expression=llm` 保留为可配置模型表达实验。"""
    coordinator = policy_audit_coordinator(session)
    try:
        analysis, explanation, usage, model_name, used_model = (
            await coordinator.explain_deviation_analysis(expression=expression)
        )
    except PolicyExplanationError as exc:
        raise BusinessError(
            str(exc),
            status_code=502,
            code="POLICY_EXPLANATION_INVALID",
        ) from exc
    return PolicyDeviationExplanationOut(
        analysis=PolicyDeviationAnalysisOut.model_validate(analysis),
        explanation=PolicyExplanationOut.model_validate(explanation, from_attributes=True),
        model_name=model_name,
        used_model=used_model,
        usage=PolicyExplanationUsageOut.model_validate(usage),
    )


@router.get("/clauses", response_model=ClauseListOut)
async def list_clauses(
    session: SessionDep,
    limit: int = Query(default=200, ge=1, le=500),
) -> ClauseListOut:
    """全部条款（含待确认候选），供管理员确认。"""
    rows = list(await policy_audit_coordinator(session).list_clauses(limit=limit))
    return ClauseListOut(
        rows=[_clause_out(row) for row in rows],
        pending=sum(1 for row in rows if not row.confirmed),
    )


@router.post("/clauses/{clause_id}/confirm", response_model=ClauseOut)
async def confirm_clause(
    clause_id: uuid.UUID,
    session: SessionDep,
    user: CurrentUser,
) -> ClauseOut:
    """人确认一条候选条款。**重复确认 → 409**（由仓库层的条件校验给出）。

    这是"条款进入覆盖矩阵与偏差判定"的唯一入口 —— 机器抽完只是候选，
    未经人确认的条款不参与任何核查（`docs/ai/先例与定位.md` 3.①）。
    """
    row = await policy_audit_coordinator(session).confirm_clause(
        clause_id, actor_id=user.id
    )
    return _clause_out(row)
