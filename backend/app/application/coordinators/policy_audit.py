"""A′ 闭环的三件事：覆盖矩阵、偏差报告、条款确认（M15）。

三个用途放在同一个协调者里，因为它们共享**同一个判据来源**：
"现在生效的已确认条款"（`clauses.list_active()`）。分开写三份，迟早出现
"矩阵用新判定、偏差报告用旧判定"这种差分 —— A′ 的价值就是四个环节对同一条款
给出同一套说法。

============================ 三类结论为什么必须分开 ============================
覆盖矩阵的"没问题"有两种来源：

  · **真的落实了**：临界点探测下每一档链里都有条款要求的角色；
  · **压根查不了**：条款没写审批角色，或条件引用了金额以外的字段。

第一种叫 `IMPLEMENTED`，第二种叫 `UNVERIFIABLE`，并**必须把原因原文带出来**。
合并成"通过"的话，界面会把"查不了"显示成"已实现" —— 这正是 A′ 想消灭的那种静默。
`domain/clause.py:classify_coverage` 是这条判据的唯一实现，这里只做数据装配。

============================ 偏差报告的两条纪律 ============================
缺级（`MISSING`）是**内控失效，要告警**；多级（`EXTRA`）通常是加了内控，**只记录**。
两者的 `kind` 由 `domain/clause.classify_deviation` 给出（缺级优先于多级），
这里只把 `kind` 翻成界面用的 `level`：

    MISSING → ALERT        （红色，需要有人看）
    EXTRA   → INFO         （灰色，记录备查）

**只判定有锚点的申请**：`approval_tasks.clause_key` 为 NULL 的历史单据不参与判定。
没锚点不等于没问题，所以报告里把"锚定了多少张申请"一起报出来，
让"0 条偏差"能被读成"这些单据里没有偏差"，而不是"全公司都没有偏差"。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Protocol

from app.application.ports import (
    ApprovalRepositoryPort,
    CatalogRepositoryPort,
    ClauseRepositoryPort,
    UnitOfWork,
)
from app.domain.clause import (
    DEVIATION_MATCH,
    DEVIATION_MISSING,
    CoverageItem,
    classify_coverage,
    classify_deviation,
)
from app.domain.decision import replay_compatibility
from app.domain.enums import (
    FLOW_APPROVED,
    DeviationKind,
    DeviationLevel,
    PolicyCoverageStatus,
)
from app.domain.event_projection import should_refresh_policy_deviation
from app.domain.policy_analysis import (
    PolicyDecisionFact,
    PolicyDeviationAnalysis,
    PolicyDeviationFact,
    build_deterministic_policy_explanation,
    build_policy_deviation_analysis,
)
from app.domain.policy_explanation import (
    PolicyExplanation,
    build_policy_explanation,
)
from app.errors import BusinessError, NotFoundError

#: 覆盖矩阵的排序权重：缺口在前（要处理），不可核查其次（要人工看），已实现最后。
_COVERAGE_ORDER = {status.value: rank for rank, status in enumerate(PolicyCoverageStatus)}

#: 偏差报告的排序权重：缺级在前。
_DEVIATION_ORDER = {kind.value: rank for rank, kind in enumerate(DeviationKind)}


@dataclass(frozen=True)
class CoverageRow:
    """覆盖矩阵的一行（一条条款 × 全部现行策略的结论）。"""

    clause_key: str
    mode: str
    version: int
    requirement: str
    source_quote: str
    status: str
    reason: str | None
    probed_fen: tuple[int, ...]
    #: `(品类编码, 说明)`；`GAP` 之外为空。
    gaps: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class DeviationRow:
    """偏差报告的一行：一张申请 × 一条锚定条款。"""

    request_id: uuid.UUID
    request_code: str
    request_title: str
    clause_key: str
    clause_version: int
    kind: str
    #: `ALERT`（缺级）/ `INFO`（多级）。
    level: str
    missing: tuple[str, ...]
    extra: tuple[str, ...]


@dataclass(frozen=True)
class DeviationReport:
    """偏差报告本体 + 三个"这份报告能覆盖多少"的口径数字。"""

    rows: tuple[DeviationRow, ...]
    alert_count: int
    info_count: int
    #: 有条款锚点的申请数。**0 不等于合规** —— 只说明还没有单据绑定条款。
    anchored_requests: int
    #: 只统计 APPROVED/REJECTED 这两类“确实被处理过”的任务所在申请。
    actual_evaluated_requests: int
    #: 锚点齐全且实际链与条款一致的申请数；与偏差/不可核查分开呈现。
    match_count: int
    #: 新锚点缺 version，或锚点指向不存在的条款版本；不猜现行条款。
    unknown_anchor_pairs: int
    #: 有审批流但没有任何条款锚点的申请；0 只说明全都有锚点，不等于合规。
    unanchored_requests: int
    #: 锚定了条款、但条款本身不可机械核查（没写审批角色）的配对数。
    unverifiable_pairs: int


@dataclass(frozen=True)
class ClauseRow:
    """条款列表/确认接口的一行。"""

    id: uuid.UUID
    clause_key: str
    version: int
    requirement: str
    source_quote: str
    required_roles: tuple[str, ...]
    condition: dict
    testable: bool
    testable_reason: str | None
    confirmed: bool
    confirmed_at: datetime | None
    effective_from: datetime
    effective_to: datetime | None
    created_at: datetime


class DecisionSnapshotReader(Protocol):
    """组合根注入的只读决策记录端口；避免 application 直接依赖 ORM。"""

    async def get_by_request(self, request_id: uuid.UUID) -> Any: ...


class ExplanationChatModel(Protocol):
    """解释专用窄端口；不暴露 Agent 工具，也不进入现有 chat 会话。"""

    name: str

    def stream(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        sources: Sequence[Any],
        on_usage: Any = None,
    ) -> AsyncIterator[str]: ...


class DeviationSnapshotStore(Protocol):
    """偏差读模型的窄端口；实现负责事件序号幂等。"""

    async def save(
        self,
        *,
        payload: dict[str, Any],
        event_id: uuid.UUID,
        event_seq: int,
        event_type: str,
    ) -> Any: ...

    async def get(self) -> Any | None: ...

    async def lock_for_refresh(self) -> None: ...


class PolicyAuditCoordinator:
    """A′ 闭环的只读查询 + 条款确认。"""

    def __init__(
        self,
        *,
        clauses: ClauseRepositoryPort,
        catalog: CatalogRepositoryPort,
        approvals: ApprovalRepositoryPort,
        decisions: DecisionSnapshotReader,
        chat_model: ExplanationChatModel | None = None,
        snapshots: DeviationSnapshotStore | None = None,
        uow: UnitOfWork,
    ) -> None:
        self._clauses = clauses
        self._catalog = catalog
        self._approvals = approvals
        self._decisions = decisions
        self._chat_model = chat_model
        self._snapshots = snapshots
        self._uow = uow

    # ---------------------------------------------------------------- 覆盖矩阵

    async def coverage(self) -> Sequence[CoverageRow]:
        """每条生效条款在**所有现行策略**上的覆盖结论。

        策略集合取 `only_active=True` 的品类：停用品类不会再有新申请走它的策略，
        拿它去比会把"历史策略与制度不一致"算成当前的缺口 —— 那是噪声，不是缺口。
        """
        categories = await self._catalog.list_categories(only_active=True)
        policies = [
            (str(category.code), dict(category.approval_policy or {}))
            for category in categories
            if category.approval_policy
        ]
        rows: list[CoverageRow] = []
        for record in await self._clauses.list_active():
            spec = self._clauses.to_spec(record)
            item = classify_coverage(spec, policies)
            rows.append(self._row(record, item))
        rows.sort(key=lambda row: (_COVERAGE_ORDER.get(row.status, 9), row.clause_key))
        return rows

    @staticmethod
    def _row(record: Any, item: CoverageItem) -> CoverageRow:
        return CoverageRow(
            clause_key=item.clause_key,
            mode=item.mode,
            version=int(record.version),
            requirement=record.requirement or "",
            source_quote=record.source_quote or "",
            status=item.status,
            reason=item.reason,
            probed_fen=item.probed_fen,
            gaps=tuple((gap.policy_code, gap.detail) for gap in item.gaps),
        )

    # ---------------------------------------------------------------- 偏差报告

    async def deviations(self) -> DeviationReport:
        """已发生审批 vs 条款：缺级告警、多级只记录。"""
        raw = await self._approvals.list_clause_deviations()
        anchors: set[tuple[str, int]] = set()
        for row in raw:
            version = row.get("clause_version")
            if version is not None:
                anchors.add((str(row["clause_key"]), int(version)))
        specs = {
            (record.clause_key, int(record.version)): self._clauses.to_spec(record)
            for record in await self._clauses.list_for_anchors(sorted(anchors))
        }

        # 同一申请会被展开成"每个锚定条款 × 每一级任务"，
        # 先按 (申请, key, version) 收拢真实处理过的角色集合。
        grouped: dict[tuple[Any, str, int | None], dict[str, Any]] = {}
        anchored: set[Any] = set()
        actual_evaluated: set[Any] = set()
        match_count = 0
        unknown_anchor_pairs = 0
        for row in raw:
            anchored.add(row["request_id"])
            if str(row.get("flow_status")) != FLOW_APPROVED:
                # 2A.9（审查 #16，2026-12-22）：只有**审批已完成**的流才参与缺级统计。
                # 进行中（RUNNING）的流"还没轮到的级"不是缺级 —— 之前会把它算成
                # ALERT 假告警并通知管理员；已驳回/已取消（REJECTED/CANCELLED）的流
                # 永远走不完，统计它同样是假缺级。
                continue
            if row["task_status"] not in {"APPROVED", "REJECTED"}:
                # 该级未被真实处理（计划或作废）——不算实际角色。
                continue
            actual_evaluated.add(row["request_id"])
            anchored.add(row["request_id"])
            clause_version = row.get("clause_version")
            key = (
                row["request_id"],
                str(row["clause_key"]),
                int(clause_version) if clause_version is not None else None,
            )
            bucket = grouped.setdefault(
                key,
                {
                    "request_id": row["request_id"],
                    "request_code": row["request_code"],
                    "request_title": row["request_title"],
                    "clause_version": clause_version,
                    "roles": set(),
                },
            )
            bucket["roles"].add(str(row["role"]))

        rows: list[DeviationRow] = []
        unverifiable = 0
        for (request_id, clause_key, clause_version), bucket in grouped.items():
            spec = (
                specs.get((clause_key, int(clause_version)))
                if clause_version is not None
                else None
            )
            if clause_version is None or spec is None:
                # 缺版本或 (key, version) 不存在：证据不足，不猜现行条款。
                unknown_anchor_pairs += 1
                continue
            if not spec.required_roles:
                unverifiable += 1
                continue
            deviation = classify_deviation(spec.required_roles, tuple(bucket["roles"]))
            if deviation.kind == DEVIATION_MATCH:
                match_count += 1
                continue
            rows.append(
                DeviationRow(
                    request_id=request_id,
                    request_code=str(bucket["request_code"]),
                    request_title=str(bucket["request_title"]),
                    clause_key=clause_key,
                    clause_version=int(clause_version),
                    kind=deviation.kind,
                    level=(
                        DeviationLevel.ALERT.value
                        if deviation.kind == DEVIATION_MISSING
                        else DeviationLevel.INFO.value
                    ),
                    missing=deviation.missing,
                    extra=deviation.extra,
                )
            )

        rows.sort(key=lambda row: (_DEVIATION_ORDER.get(row.kind, 9), row.request_code))
        unanchored = await self._approvals.count_unanchored_requests()
        return DeviationReport(
            rows=tuple(rows),
            alert_count=sum(1 for row in rows if row.level == DeviationLevel.ALERT.value),
            info_count=sum(1 for row in rows if row.level == DeviationLevel.INFO.value),
            anchored_requests=len(anchored),
            actual_evaluated_requests=len(actual_evaluated),
            match_count=match_count,
            unknown_anchor_pairs=unknown_anchor_pairs,
            unanchored_requests=unanchored,
            unverifiable_pairs=unverifiable,
        )

    async def deviation_analysis(self) -> PolicyDeviationAnalysis:
        """装配偏差解释证据卡；只按申请自己的决策记录精确关联。"""
        report = await self.deviations()
        decision_facts: list[PolicyDecisionFact] = []
        seen: set[uuid.UUID] = set()
        actual_roles_by_request: dict[uuid.UUID, tuple[str, ...]] = {}
        for row in report.rows:
            if row.request_id in seen:
                continue
            seen.add(row.request_id)
            record = await self._decisions.get_by_request(row.request_id)
            if record is None:
                continue
            planned = [str(step["role"]) for step in record.output_chain or []]
            actual: list[str] = []
            actual_seen: set[str] = set()
            for task in await self._approvals.list_tasks(request_id=row.request_id):
                if task.status not in {"APPROVED", "REJECTED"}:
                    continue
                role = str(task.role)
                if role not in actual_seen:
                    actual_seen.add(role)
                    actual.append(role)
            actual_roles_by_request[row.request_id] = tuple(actual)
            decision_facts.append(
                PolicyDecisionFact(
                    request_id=row.request_id,
                    policy_version=int(record.policy_version),
                    engine_version=str(record.engine_version),
                    planned_roles=tuple(planned),
                    actual_roles=actual_roles_by_request[row.request_id],
                    replay_compatibility=replay_compatibility(
                        str(record.engine_version)
                    ).value,
                )
            )

        return build_policy_deviation_analysis(
            [
                PolicyDeviationFact(
                    request_id=row.request_id,
                    request_code=row.request_code,
                    request_title=row.request_title,
                    clause_key=row.clause_key,
                    clause_version=row.clause_version,
                    kind=row.kind,
                    level=row.level,
                    missing=row.missing,
                    extra=row.extra,
                )
                for row in report.rows
            ],
            decision_facts,
            metrics={
                "actual_evaluated_requests": report.actual_evaluated_requests,
                "unanchored_requests": report.unanchored_requests,
                "unknown_anchor_pairs": report.unknown_anchor_pairs,
                "unverifiable_pairs": report.unverifiable_pairs,
            },
        )

    async def refresh_snapshot(self, event: Any) -> Any | None:
        """审批事件后刷新证据卡；重复/过期事件不覆盖，也不调用 LLM。"""

        if self._snapshots is None:
            raise BusinessError(
                "偏差读模型存储未装配。",
                status_code=503,
                code="POLICY_PROJECTION_UNAVAILABLE",
            )
        event_type = str(event.event_type)
        if not should_refresh_policy_deviation(event_type):
            return None
        await self._snapshots.lock_for_refresh()
        event_seq = int(event.seq)
        analysis = await self.deviation_analysis()
        payload = json.loads(
            json.dumps(asdict(analysis), ensure_ascii=False, default=str)
        )
        result = await self._snapshots.save(
            payload=payload,
            event_id=uuid.UUID(str(event.id)),
            event_seq=event_seq,
            event_type=event_type,
        )
        return result.record

    async def snapshot(self) -> Any | None:
        """读取最近一次确定性证据卡投影；没有事件时明确返回 None。"""

        if self._snapshots is None:
            raise BusinessError(
                "偏差读模型存储未装配。",
                status_code=503,
                code="POLICY_PROJECTION_UNAVAILABLE",
            )
        return await self._snapshots.get()

    async def explain_deviation_analysis(
        self,
        *,
        expression: str = "deterministic",
    ) -> tuple[PolicyDeviationAnalysis, PolicyExplanation, dict[str, Any], str, bool]:
        """默认输出确定性事实摘要；`llm` 是可选表达层实验。"""
        analysis = await self.deviation_analysis()
        if expression != "llm":
            return (
                analysis,
                build_deterministic_policy_explanation(analysis),
                {},
                "deterministic-policy-facts",
                False,
            )
        if self._chat_model is None:
            raise BusinessError(
                "偏差解释模型未配置；请先配置 OpenAI 兼容对话模型。",
                status_code=503,
                code="POLICY_EXPLANATION_MODEL_UNAVAILABLE",
            )

        allowed_codes = {finding.request_code for finding in analysis.findings}
        prompt = json.dumps(asdict(analysis), ensure_ascii=False, default=str)
        usage: dict[str, Any] = {}

        def record_usage(value: Any) -> None:
            usage.update(
                {
                    "prompt_tokens": getattr(value, "prompt_tokens", None),
                    "completion_tokens": getattr(value, "completion_tokens", None),
                    "model": getattr(value, "model", None),
                }
            )

        pieces: list[str] = []
        async for piece in self._chat_model.stream(
            system_prompt=(
                "你是采购内控偏差解释助手。只解释用户提供的 JSON 事实，"
                "不要补造申请单号、角色、金额或结论。"
                "只输出 UTF-8 JSON 对象，字段固定为 summary、impact、"
                "recommendations、limitations。summary/impact 是字符串，"
                "recommendations/limitations 是字符串数组。不要输出 Markdown。"
            ),
            user_prompt=prompt,
            sources=(),
            on_usage=record_usage,
        ):
            if isinstance(piece, str) and piece:
                pieces.append(piece)

        explanation = build_policy_explanation(
            "".join(pieces),
            allowed_request_codes=allowed_codes,
        )
        return analysis, explanation, usage, str(self._chat_model.name), True

    # ---------------------------------------------------------------- 条款确认

    async def list_clauses(self, *, limit: int = 200) -> Sequence[ClauseRow]:
        """全部条款（含未确认候选），新→旧 —— 界面据此发起确认。"""
        return [self._clause_row(record) for record in await self._clauses.list_all(limit=limit)]

    async def confirm_clause(
        self, clause_id: uuid.UUID, *, actor_id: uuid.UUID
    ) -> ClauseRow:
        """人确认一条候选条款。

        `ClauseRepository.confirm` 已经把三条不变式写在仓库层了：
        不存在 → 404；重复确认 → 409；取代旧版时先结束旧版再点亮新版。
        这里只补两件：把"谁确认的"传下去，以及**提交事务**（仓库只 flush）。
        """
        record = await self._clauses.get(clause_id)
        if record is None:
            raise NotFoundError(f"条款不存在：{clause_id}")
        updated = await self._clauses.confirm(clause_id, confirmed_by=actor_id)
        await self._uow.commit()
        return self._clause_row(updated)

    @staticmethod
    def _clause_row(record: Any) -> ClauseRow:
        return ClauseRow(
            id=record.id,
            clause_key=record.clause_key,
            version=int(record.version),
            requirement=record.requirement or "",
            source_quote=record.source_quote or "",
            required_roles=tuple(str(role) for role in (record.required_roles or [])),
            condition=dict(record.condition or {}),
            testable=bool(record.testable),
            testable_reason=record.testable_reason,
            confirmed=record.confirmed_at is not None,
            confirmed_at=record.confirmed_at,
            effective_from=record.effective_from,
            effective_to=record.effective_to,
            created_at=record.created_at,
        )


__all__ = [
    "ClauseRow",
    "CoverageRow",
    "DeviationReport",
    "DeviationRow",
    "PolicyAuditCoordinator",
]
