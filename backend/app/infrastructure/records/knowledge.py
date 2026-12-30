"""知识库与问答的四张表（M11）。

    knowledge_docs     制度文档（含**版本**与**生效时间**）
    knowledge_chunks   切分后的片段（含 `embedding vector(256)`）
    chat_sessions      会话
    chat_messages      消息与**引用来源**（`sources` 存 JSONB —— 见下）

============================ 三处不肯让步的设计 ============================
**1. 版本与生效时间必须落库，检索只取"当前生效版本"。**
   制度修订后，如果新旧条文同时被检索到，模型会把**已作废的规定**和现行规定
   一起引给用户 —— 对"制度助手"来说，**这比查不到更糟**（查不到用户会去问人，
   引错了用户会照着办）。所以每份文档带 `version` + `effective_from`，
   检索时按"同一份制度"分组、每组只取 `effective_from <= now()` 里版本最大的那一版。

**2. `embedding_model` 必须与向量一起存。**
   换 embedding 模型几乎必然换维度，而混用两种模型的向量会让检索结果
   **静默变差**（距离不可比，排序变成噪声），且极难排查。
   把模型名（含维度，如 `local-hash-256`）写在文档上，将来重灌时一眼看得出
   哪些文档是旧模型算的。

**3. `sources` 存 JSONB 而不是再开一张 `chat_sources` 表。**
   计划里列了 `chat_sources`，这里没有单独建表，理由：
   引用来源的主读法是"跟着某条回答一起显示"；H-007 增加的"按来源反查回答"
   仍然只查同一张表的 JSONB，不需要拆表后的额外 JOIN 与外键级联。
   JSONB 里存的是不可变的快照（文档标题 + 版本 + 片段号 + 打分），
   这正是审计想要的形态：**回答当时引用的是什么，事后不随文档改动而变**。

   H-007 用 `jsonb_path_ops` GIN 索引支撑 `sources @> '[{"doc_id": ...}]'`。
   索引只按 `doc_id` 精确反查；版本与片段仍从回答当时的快照里白名单提取。

============================ 关于 `chunk_no` 与下标 ============================
`start_offset` / `end_offset` 存的是**原文字符下标**：计划里专门点了这一条
（"出问题时你能一眼看出是『没检索到』还是『切碎了』"）。
它们是排障入口，不是装饰。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.embedding import VECTOR_DIM
from app.domain.enums import ChatMessageRole, KnowledgeDocStatus
from app.infrastructure.records.base import Base

#: 文档处理状态。`PENDING` 是"文件收下了、文本还没切"——
#: 切分与 embedding 可能失败（文件坏了 / 没有可用文本），
#: 那时文档停在 `FAILED` 并带上原因，**不是删掉**（否则用户不知道为什么没生效）。
DOC_PENDING = KnowledgeDocStatus.PENDING.value
DOC_READY = KnowledgeDocStatus.READY.value
DOC_FAILED = KnowledgeDocStatus.FAILED.value
DOC_STATUSES: tuple[str, ...] = tuple(status.value for status in KnowledgeDocStatus)

#: 消息角色。只有两种 —— 没有 system/tool 角色：这个助手**不能执行操作**，
#: 所以也不需要"工具调用"这类角色（那是另一套权限模型）。
ROLE_USER = ChatMessageRole.USER.value
ROLE_ASSISTANT = ChatMessageRole.ASSISTANT.value
MESSAGE_ROLES: tuple[str, ...] = tuple(role.value for role in ChatMessageRole)


class KnowledgeDocRecord(Base):
    """一份制度文档的**某一版**。

    `source_key` 是"同一份制度"的稳定标识（例如 `procurement-policy`）。
    同一 `source_key` 下 `version` 不能重复（`uq_knowledge_doc_version`）——
    这是版本机制的地基：检索要按它分组取最大版本。
    """

    __tablename__ = "knowledge_docs"
    __table_args__ = (
        CheckConstraint("version > 0", name="ck_knowledge_doc_version_positive"),
        CheckConstraint(
            "status IN (" + ", ".join(f"'{value}'" for value in DOC_STATUSES) + ")",
            name="ck_knowledge_doc_status_known",
        ),
        UniqueConstraint("source_key", "version", name="uq_knowledge_doc_version"),
        # 检索的主查询：按 source_key 分组取"已生效里版本最大"的那一版
        Index("ix_knowledge_docs_key_version", "source_key", "version"),
        Index("ix_knowledge_docs_effective", "effective_from"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    #: "同一份制度"的稳定标识。改标题不算换制度，改这份 key 才算。
    source_key: Mapped[str] = mapped_column(String(120), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    #: 同一份制度的第几版（从 1 开始）
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    #: 这一版从什么时候生效。检索只取 `<= now()` 的版本
    effective_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    #: 原始文件在对象存储里的键（**UUID 命名**，沿用 M9 的纪律）。
    #: 文本是打字粘贴进来的时候为空 —— 那种情况没有原文文件。
    storage_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    filename: Mapped[str | None] = mapped_column(String(300), nullable=True)
    content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    #: 归一化后的全文。留着它有三个用处：重新切分、人工核对切分结果、按 offset 回查
    content: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    #: **是否参与检索**（批次 A3）。停用/归档 = `False`：
    #: 原文、片段、切分记录都保留，只是 `current_doc_ids` 不再选它。
    #: 与 `status` 分开：`status` 描述“处理到哪一步”，`active` 描述“现在用不用”。
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    #: 停用原因（给人看，也是审计 before/after 的一部分）
    archive_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    #: 停用时间；恢复时清空（历史仍可在 `audit_logs` 里查）
    archived_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: 失败原因（`status = FAILED` 时给人和运维看）
    failure_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    #: 这份文档的向量是哪个模型算的（**含维度**，如 `local-hash-256`）
    embedding_model: Mapped[str] = mapped_column(String(80), nullable=False)
    # RESTRICT：谁上传的要留得住（知识库是"制度依据"，来源必须可追）
    uploaded_by: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class KnowledgeChunkRecord(Base):
    """切分后的片段（含向量）。"""

    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        CheckConstraint("chunk_no >= 0", name="ck_knowledge_chunk_no_non_negative"),
        CheckConstraint("start_offset >= 0", name="ck_knowledge_chunk_start_non_negative"),
        CheckConstraint("end_offset > start_offset", name="ck_knowledge_chunk_range_valid"),
        UniqueConstraint("doc_id", "chunk_no", name="uq_knowledge_chunk_no"),
        # HNSW + 余弦距离。**这是 M11 检索性能的全部**：
        # 不建索引时每次查询都是全表扫描 + 逐行算距离，几万片之后肉眼可见地慢。
        # `vector_cosine_ops` 必须与查询里用的算子一致（`<=>` 余弦距离），
        # 用错算子（例如 l2）时索引不会被使用，查询照样能跑 —— 只是慢，不报错。
        Index(
            "ix_knowledge_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    doc_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_docs.id", ondelete="CASCADE"), nullable=False
    )
    chunk_no: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    #: 原文字符下标 `[start_offset, end_offset)` —— 排障入口（见模块说明）
    start_offset: Mapped[int] = mapped_column(Integer, nullable=False)
    end_offset: Mapped[int] = mapped_column(Integer, nullable=False)
    #: ⚠️ 维度与 `domain/embedding.VECTOR_DIM` **必须一致**（两个数字一起改）。
    #: 不一致时插入会直接报错（这是好事：总比静默存进不可比的向量强）。
    embedding: Mapped[list[float]] = mapped_column(Vector(VECTOR_DIM), nullable=False)


class ChatSessionRecord(Base):
    """一次问答会话。"""

    __tablename__ = "chat_sessions"
    __table_args__ = (Index("ix_chat_sessions_user_created", "user_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    #: 会话标题 = 第一个问题（截断）。不为它单开一个"起标题"的动作 ——
    #: 让用户先想标题再提问，是把系统的工作推给人。
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    #: 显式建单引导的持久化状态；只承接“选品类 → 逐项追问 → 待确认”。
    #: 普通制度问答保持 NULL，不把闲聊问题误判成表单续答。
    draft_state: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ChatMessageRecord(Base):
    """会话里的一条消息（用户问题或助手回答）。

    `sources` 只在助手消息上有值，且是**回答当时**的不可变快照
    （见模块说明第 3 条）。
    """

    __tablename__ = "chat_messages"
    __table_args__ = (
        CheckConstraint(
            "role IN (" + ", ".join(f"'{value}'" for value in MESSAGE_ROLES) + ")",
            name="ck_chat_message_role_known",
        ),
        # 回答类型的枚举约束（2C.6 / #35，迁移 b5d6e7f8a9c0）；NULL = 旧记录
        CheckConstraint(
            "answer_type IS NULL OR answer_type IN ('ANSWER', 'EXTRACTIVE', 'REFUSAL',"
            " 'FOLLOWUP', 'SMALLTALK', 'DRAFT_GUIDANCE', 'FAILURE')",
            name="ck_chat_messages_answer_type_known",
        ),
        # 同一次回答的"来源校验是否通过"也要落库：它是排障与将来收紧策略的样本
        Index("ix_chat_messages_session_seq", "session_id", "seq"),
        # H-007：`sources @> '[{"doc_id": ...}]'` 是管理员归档前的反查路径。
        # `jsonb_path_ops` 比默认 ops 更小、更适合纯包含查询。
        Index(
            "ix_chat_messages_sources_gin",
            "sources",
            postgresql_using="gin",
            postgresql_ops={"sources": "jsonb_path_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    #: 消息次序。用 `MAX(seq) + 1` 在**同一事务**里算 —— 与 M10 的
    #: `payments.attempt_no` 同一个套路（并发下由唯一约束兜底）。
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    #: 引用来源快照（不可变）。没有引用时是 `NULL` 而不是 `[]` ——
    #: "这条回答没有来源"与"有来源但列表为空"是同一件事，但 NULL 让
    #: "这是不是一条助手消息"这类判断更干净。
    sources: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSONB, nullable=True
    )
    #: 溯源校验发现的问题（空 = 通过）。**落库而不是只写日志**：
    #: 计划里定的第一版策略是"不阻断，但把问题记下来"，
    #: 记在库里才能积累样本、决定将来是重试还是拒答。
    #:
    #: ⚠️ 它只装**第一层**（引用编号完整性）的问题。第二层（内容支撑性）
    #: 落在下面的 `support_details` —— **两层分开存**是因为它们的处置不同：
    #: 编号造假是"模型违规"，内容不支撑更可能是"来源本身不够清楚"，
    #: 混在一个数组里就再也统计不出各自的比例。
    citation_problems: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
    #: 第二层校验的问题明细：`[{"kind": ..., "detail": ..., "sentence_index": ...}]`。
    #: 存结构而不是字符串，是为了按 `kind` 统计"哪一类问题最多"
    #: （文案会改，类别不会）。
    support_details: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSONB, nullable=True
    )
    #: **Faithfulness 的规则法近似**（有引用的句子中未被发现问题的比例）。
    #: ⚠️ `NULL` 与 `0.0` 必须区别对待：前者是"这次回答不适用该指标"
    #: （没有引用句），后者是"有引用的句子全都不可信" ——
    #: 汇总评测均值时把"不适用"当成 0 分会**系统性压低**指标。
    support_rate: Mapped[float | None] = mapped_column(nullable=True)
    #: 检索最高分与"是否调用了模型" —— 验收项"检索为空时日志里能看到未调用模型"
    #: 在界面与库里的落点。
    top_score: Mapped[float | None] = mapped_column(nullable=True)
    #: ============================ 延迟与成本（可观测）============================
    #: 两段延迟**分开记**，因为它们要回答不同的问题：
    #:   `retrieval_ms` 大 → 查索引/向量检索的问题（加索引、改 top-k）
    #:   `model_ms`     大 → 模型或网络的问题（换模型、减上下文、加超时）
    #: 合起来只记一个"总耗时"就分不清该改哪边 —— 与"检索评测与生成评测必须解耦"同一条理由。
    retrieval_ms: Mapped[int | None] = mapped_column(nullable=True)
    model_ms: Mapped[int | None] = mapped_column(nullable=True)
    #: token 用量。**可能为空**：流式接口默认不返回 usage，
    #: 拿不到时留 `NULL` 而不是估算（估算值混进真实用量会让账算不清）。
    prompt_tokens: Mapped[int | None] = mapped_column(nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(nullable=True)
    #: 估算成本，单位**微元**（1e-6 元）。
    #: 为什么用 `BIGINT` 而不是 `Integer`：`Integer` 上限是 21 亿微元 = **2147 元** ——
    #: 一个月的 token 费用很容易超过它，而 PostgreSQL 在溢出时会**直接报错**，
    #: 于是"成本统计"会在某个不起眼的时刻开始写不进去。
    #: 与"金额一律整数分 + BIGINT"是同一条纪律：钱相关的字段不要用会溢出的宽度。
    #: 本地模型不产生费用，所以它是 `0` 而不是 `NULL`（"确实是 0 元"与"不知道多少钱"不同）。
    estimated_cost_micros: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    used_model: Mapped[bool] = mapped_column(nullable=False, default=False)
    #: 回答类型（2C.6 / #35 + E6，迁移 b5d6e7f8a9c0）：
    #: ANSWER / EXTRACTIVE（抽取降级）/ REFUSAL（拒答）/ FOLLOWUP（追问）/
    #: SMALLTALK / DRAFT_GUIDANCE / FAILURE。**可空**：旧记录没有这个字段，
    #: 指标统计对 NULL 回落到旧启发式（`used_model=False` 等），不猜类型。
    #: 之前 `ai_metrics` 只能靠 `used_model=False` 反推拒答 —— 闲聊/追问/
    #: 抽取全是 False，全被算进拒答，指标长期虚高。
    answer_type: Mapped[str | None] = mapped_column(String(16), nullable=True)
    #: 生成这条回答使用的 Prompt 版本（阶段 11）。用户消息为 NULL。
    prompt_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ChatFeedbackRecord(Base):
    """一个用户对一条回答的唯一有效反馈（H-008）。

    `unique(message_id, user_id)` 是“一人一票”的数据库守卫；再次提交同一条
    消息的反馈时由仓储做 upsert 覆盖，不生成第二行。`chat_feedback` 不自动
    改 Prompt、不自动训练，也不进门禁，只作为人工复核前的坏例来源。
    """

    __tablename__ = "chat_feedback"
    __table_args__ = (
        CheckConstraint("rating IN (-1, 1)", name="ck_chat_feedback_rating_known"),
        UniqueConstraint("message_id", "user_id", name="uq_chat_feedback_once"),
        Index("ix_chat_feedback_rating_created", "rating", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chat_messages.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    rating: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
