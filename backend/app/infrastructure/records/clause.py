"""条款（A′）：把制度里"可执行的那一句"存成带出处的记录。

============================ 这张表为什么存在 ============================
在它之前，制度与审批是**两套互不相干的事实**：

    制度 → 切块 → 向量 → 被 RAG 引用（只能"被引用"，没有"依据"的概念）
    approval_policy → JSON → 结构校验 → 逐单算审批链

于是"制度写着 ≥50 万需总经理，某品类的策略里没有总经理这一级"这件事，
系统里**没有任何一处会去比对**。`clauses` 就是那个比对所需的第三份事实，
而 `clause_key` 是四处共用的**同一个标识**（见 `docs/ai/先例与定位.md` 第六节）。

============================ 三个必须守住的点 ============================
① **未确认的条款不参与核查**。机器抽的条款字段级质量实测只有 0.24–0.39
   （Policy→Tests 的数字，见先例与定位 3.①），把它当真相会让矩阵图自我欺骗。
   所以 `confirmed_at` / `confirmed_by` 是**成对**的非空条件（有 DB CHECK 守着）。

② **出处必须在库里，而不是靠外键活着**。`source_quote` 存原文片段、
   `source_doc_id` / `source_doc_version` 存出处快照 —— 都是普通列，
   **不挂外键**。理由：知识库文档是可以被删掉的（`EVAL-` 语料、过期制度），
   而条款是**审计依据**。外键 + CASCADE 会让"删了文档，条款的出处就没了"；
   外键 + RESTRICT 又会让清理脚本被条款卡住。所以存快照，
   `source_chunk_id` 只作为"还能点过去看"的便利链接，`ON DELETE SET NULL`。

③ **条款有版本，历史单据必须能指回当时那一版**。同一个 `clause_key`
   可以有多条记录（版本递增），用生效区间表达"什么时候起是这个意思"，
   并靠一条部分唯一索引保证"同时只有一条已确认且未结束的版本"。
   没有这条约束，两次抽取就会造出两条同时生效的条款，而偏差报告
   按哪一条判都"说得通" —— 那是归因错误的源头。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.records.base import Base


class ClauseRecord(Base):
    """一条条款（某个版本）。"""

    __tablename__ = "clauses"
    __table_args__ = (
        # 同一 clause_key 的版本号唯一 —— 重新抽取/修订都走"新版本"，不就地改
        UniqueConstraint("clause_key", "version", name="uq_clauses_key_version"),
        # **同时只能有一条"已确认且还没结束"的版本**。
        # 部分唯一索引（PostgreSQL 专有）是这里唯一能表达"同时"的办法：
        # 普通的 UNIQUE 会连历史版本一起禁掉，而历史必须留着。
        Index(
            "uq_clauses_active_confirmed",
            "clause_key",
            unique=True,
            postgresql_where=text("effective_to IS NULL AND confirmed_at IS NOT NULL"),
        ),
        CheckConstraint("version >= 1", name="ck_clauses_version_positive"),
        CheckConstraint(
            "effective_to IS NULL OR effective_to > effective_from",
            name="ck_clauses_effective_window",
        ),
        # 确认时间与确认人**成对**：有其一必有其二。
        # 只写时间的记录无法追责，只写人的无法排序 —— 两种半残状态都不该存在。
        CheckConstraint(
            "(confirmed_at IS NULL) = (confirmed_by IS NULL)",
            name="ck_clauses_confirmed_pair",
        ),
        CheckConstraint(
            "jsonb_typeof(condition) = 'object'", name="ck_clauses_condition_object"
        ),
        CheckConstraint(
            "jsonb_typeof(required_roles) = 'array'", name="ck_clauses_roles_array"
        ),
        # 找"现在生效的有哪些"（覆盖矩阵每次打开都要查）
        Index("ix_clauses_effective", "effective_from", "effective_to"),
        Index("ix_clauses_doc", "source_doc_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    #: **对外稳定标识**，形如 `EMERGENCY-PURCHASE-3.2`。
    #: 它同时出现在：回答里的引用、`approval_policy` 的步骤、
    #: `approval_tasks` 的执行行、偏差报告。形状由
    #: `domain/clause.py::clause_key_is_valid` 约束（保存时必须校验）。
    clause_key: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    #: 条款的生效区间。**这是"条款这一版"的区间，不是法规本身的生效日期** ——
    #: 后者在 `knowledge_docs.effective_from` 上，两者不要混。
    effective_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    #: NULL = 仍然生效。改成非空就是"这一版被新版取代了"。
    effective_to: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # ---- 出处（快照 + 便利链接，理由见模块说明②）----
    #: 指向片段，仅供"点过去看原文"。**允许被置空**（片段随文档删除）。
    source_chunk_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("knowledge_chunks.id", ondelete="SET NULL"), nullable=True
    )
    source_doc_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    source_doc_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: 条款的**原文片段**（逐字）。它让"依据"不依赖任何别的表还活着。
    source_quote: Mapped[str] = mapped_column(Text, nullable=False)

    # ---- 内容 ----
    #: 自然语言要求（给人读，也是回答引用时展示的那句）。
    requirement: Mapped[str] = mapped_column(Text, nullable=False)
    #: 例外（第一版不参与判定，只展示）。
    exceptions: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    #: **可执行谓词**，形状与 `approval_policy.steps[].when` 完全一致
    #: （`{"gte": ["amount_fen", 500000]}`）。**刻意不新造第二套表达式语言**：
    #: 两套语言 = 两套校验器，漂移是必然的（见先例与定位 4.1）。
    condition: Mapped[dict] = mapped_column(JSONB, nullable=False)
    #: 条款要求参与审批的角色（`["GM"]`）。空数组 = 不可机械核查。
    required_roles: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    #: 需要留存的证据（如 `["比价单"]`）。第一版只展示。
    evidence: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)

    #: 是否能被机械核查。**不可核查要写原因**（`testable_reason`），
    #: 因为它与"没问题"在界面上必须能分开 —— 混在一起那张矩阵就是在骗人。
    testable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    testable_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    #: 人工确认。两者要么都有、要么都没有（DB CHECK 守着）。
    confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    confirmed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
