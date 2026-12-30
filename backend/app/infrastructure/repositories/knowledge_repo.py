"""知识库的数据访问（M11）。

纪律同其他仓库：**只 flush()，不 commit()** —— 事务边界在用例层。

============================ 两处要害 SQL，各守一条不变量 ============================

**① 版本过滤（`_current_doc_ids`）：检索只取"当前生效版本"。**
   一份制度改了 3 版，库里就有 3 份文档、3 套片段。检索必须只命中
   **已生效里版本最大**的那一版 —— 否则模型会把已作废的规定和现行规定
   一起引给用户，**这比查不到更糟**（查不到用户会去问人，引错了用户会照着办）。

   实现用 PostgreSQL 的 `DISTINCT ON (source_key) ... ORDER BY source_key, version DESC`：
   一句话就能表达"按制度分组、每组取版本最大"，比"先查全部再在 Python 里筛"
   少一次全表搬运。

**② 向量检索（`search_chunks`）：只在这批文档的片段里按余弦距离排序。**
   两件事必须同时做对：
     - 查询里的算子与索引的算子**一致**（索引是 `vector_cosine_ops`，
       排序就必须用 `cosine_distance`）。用错时索引不被使用，**查询照样能跑，只是慢** ——
       不报错，所以最容易漏；
     - `WHERE doc_id = ANY(...)` 把范围先缩小到当前生效版本。
       少了它，作废版本的片段照样会被检索到（第 ① 条就白做了）。

============================ 为什么相似度在 Python 里算而不是写进 SQL ============================
`score = 1 - cosine_distance`。两者的排序是**反的**，所以 SQL 里按距离升序、
应用层再取 `1 - 距离` 当分数。把这个换算写在 SQL 的 `ORDER BY` 里也行，
但那样"排序键"和"对外分数"就成了两个地方各写一遍 ——
换算只有一处（`_to_source`），排序只有一处（`ORDER BY`），改哪个都不会漏掉另一个。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.domain.embedding import VECTOR_DIM
from app.domain.retrieval_fusion import CANDIDATE_MULTIPLIER
from app.infrastructure.records.knowledge import (
    DOC_FAILED,
    DOC_PENDING,
    DOC_READY,
    ROLE_ASSISTANT,
    ROLE_USER,
    ChatFeedbackRecord,
    ChatMessageRecord,
    ChatSessionRecord,
    KnowledgeChunkRecord,
    KnowledgeDocRecord,
)


class KnowledgeRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # ------------------------------------------------------------------ 文档

    async def create_doc(
        self,
        *,
        source_key: str,
        title: str,
        version: int,
        effective_from: datetime,
        storage_key: str | None,
        filename: str | None,
        content_type: str,
        content: str,
        embedding_model: str,
        uploaded_by: uuid.UUID,
    ) -> KnowledgeDocRecord:
        """建文档，状态先落 `PENDING`。

        **先 PENDING 再切分**：切分与 embedding 可能失败（文件坏了、抽不出文本），
        那时文档停在 `FAILED` 并带上原因，用户看得到"为什么不生效"。
        如果一开始就写 `READY`，失败之后库里留下一份"看起来正常但没有任何片段"的文档，
        检索时它永远命中不了，而没人知道为什么。

        `UNIQUE(source_key, version)`：用例层已经查过一次并给了 409，
        这里是**兜底**（两个请求同时传同一版时唯一约束才是真正的守门人）。
        """
        record = KnowledgeDocRecord(
            source_key=source_key,
            title=title,
            version=version,
            effective_from=effective_from,
            storage_key=storage_key,
            filename=filename,
            content_type=content_type,
            content=content,
            status="PENDING",
            embedding_model=embedding_model,
            uploaded_by=uploaded_by,
        )
        self.session.add(record)
        # ⚠️ **必须显式 flush**：交给后面某个查询去 flush 的话，唯一约束会在
        # "那条无关的 SQL" 上炸出来，调用方的 `except IntegrityError` 接不住 ——
        # 用户看到的是 503 而不是 409（实测踩到）。让异常在**最接近它原因的地方**抛出。
        await self.session.flush()
        return record

    async def get_doc(
        self, doc_id: uuid.UUID, *, populate_existing: bool = False
    ) -> KnowledgeDocRecord | None:
        """按 id 取文档。

        `populate_existing=True` 用于**条件更新之后回读**：批量 UPDATE
        (`synchronize_session=False`) 不会刷新会话里已有的对象，直接 `get`
        可能拿到旧值（“停用成功了，页面还显示 active=True”）。
        """
        if not populate_existing:
            return await self.session.get(KnowledgeDocRecord, doc_id)
        statement = (
            select(KnowledgeDocRecord)
            .where(KnowledgeDocRecord.id == doc_id)
            .execution_options(populate_existing=True)
        )
        return (await self.session.scalars(statement)).one_or_none()

    async def latest_version_of(self, source_key: str) -> int:
        """这份制度现有的最大版本号（没有就是 0）。用例层据此算下一版。"""
        statement = select(func.coalesce(func.max(KnowledgeDocRecord.version), 0)).where(
            KnowledgeDocRecord.source_key == source_key
        )
        return int((await self.session.scalars(statement)).one())

    async def version_exists(self, *, source_key: str, version: int) -> bool:
        """这一版是不是已经传过了。

        ============================ 为什么要**显式查**，不能只靠唯一约束 ============================
        项目里"先查再写"通常是被禁止的（并发下会漏），但这里查的**不是并发条件**，
        而是一条业务规则的提前告知：`UNIQUE(source_key, version)` 当然会拦住重复，
        可它拦住的时机在**切分与向量化之后**的 flush 上 ——
        那时异常从"插入片段"那条 SQL 冒出来，`except IntegrityError` 接不住，
        用户看到的是 **503「数据库暂不可用」**（实测踩到，指错方向）。

        真正防并发的仍然是那条唯一约束（两个请求同时传同一版时由它兜底），
        这里的查重只负责把**绝大多数情况下**的错误变成一句人话。
        """
        statement = select(KnowledgeDocRecord.id).where(
            KnowledgeDocRecord.source_key == source_key,
            KnowledgeDocRecord.version == version,
        )
        return (await self.session.scalars(statement)).first() is not None

    async def list_docs(self) -> list[KnowledgeDocRecord]:
        """全部文档，新的在前（管理页用）。

        **不过滤生效时间**：管理员要看到自己刚上传、还没生效的那一版。
        """
        statement = select(KnowledgeDocRecord).order_by(
            KnowledgeDocRecord.source_key, KnowledgeDocRecord.version.desc()
        )
        return list((await self.session.scalars(statement)).all())

    async def chunk_count_of(self, doc_id: uuid.UUID) -> int:
        statement = select(func.count(KnowledgeChunkRecord.id)).where(
            KnowledgeChunkRecord.doc_id == doc_id
        )
        return int((await self.session.scalars(statement)).one())

    async def mark_ready(self, doc_id: uuid.UUID) -> None:
        record = await self.session.get(KnowledgeDocRecord, doc_id)
        if record is not None:
            record.status = DOC_READY
            record.failure_reason = None

    async def mark_failed(self, doc_id: uuid.UUID, *, reason: str) -> None:
        record = await self.session.get(KnowledgeDocRecord, doc_id)
        if record is not None:
            record.status = DOC_FAILED
            record.failure_reason = reason[:500]

    async def archive_doc(self, doc_id: uuid.UUID, *, reason: str) -> bool:
        """停用/归档：条件更新，已经停用的再停一次返回 False。

        只改 `active` 与归档字段，**不动 `status` / 原文 / 片段**：
        停用是“不再参与检索”，不是“处理失败”，回滚（恢复）也不需要重算向量。
        """
        statement = (
            update(KnowledgeDocRecord)
            .where(
                KnowledgeDocRecord.id == doc_id,
                KnowledgeDocRecord.active.is_(True),
            )
            .values(
                active=False,
                archive_reason=reason[:200],
                archived_at=func.now(),
            )
            .returning(KnowledgeDocRecord.id)
            .execution_options(synchronize_session=False)
        )
        return (await self.session.execute(statement)).scalar_one_or_none() is not None

    async def restore_doc(self, doc_id: uuid.UUID) -> bool:
        """恢复：把停用的文档重新放回检索范围；原因与时间清空（历史在审计里）。"""
        statement = (
            update(KnowledgeDocRecord)
            .where(
                KnowledgeDocRecord.id == doc_id,
                KnowledgeDocRecord.active.is_(False),
            )
            .values(active=True, archive_reason=None, archived_at=None)
            .returning(KnowledgeDocRecord.id)
            .execution_options(synchronize_session=False)
        )
        return (await self.session.execute(statement)).scalar_one_or_none() is not None

    async def claim_failed_doc(self, doc_id: uuid.UUID) -> bool:
        """把 `FAILED` 原子地认领成 `PENDING`（重试入口的并发守卫）。

        为什么必须是**条件更新**而不是"先查再改"：两个管理员同时点「重新处理」时，
        两边都会先读到 `FAILED`；只查不锁的话，两边都会去切分与算向量，
        后提交的那一份会覆盖前一份（`replace_chunks` 是先删后插，不报错）。
        受影响行数为 1 才拿到这份工作，另一方得到 0 行 → 409「刚刚有人重试了」。

        `PENDING` 在这里的含义是"正在重新处理"（与上传时的初始状态同一个值）。
        如果进程在中途崩溃，它会停在 `PENDING` —— 这是**宁可卡住也不重复处理**的
        取舍：重试入口只接受 `FAILED`，需要人工判断时再去库/日志里看。
        """
        statement = (
            update(KnowledgeDocRecord)
            .where(
                KnowledgeDocRecord.id == doc_id,
                KnowledgeDocRecord.status == DOC_FAILED,
            )
            .values(status=DOC_PENDING, failure_reason=None)
            .returning(KnowledgeDocRecord.id)
        )
        claimed = (await self.session.execute(statement)).scalar_one_or_none()
        return claimed is not None

    # ------------------------------------------------------------------ 片段

    async def replace_chunks(
        self,
        doc_id: uuid.UUID,
        chunks: Sequence[tuple[int, str, int, int, list[float]]],
    ) -> int:
        """整批替换这份文档的片段：`(chunk_no, content, start, end, embedding)`。

        **先删后插**而不是"逐条 upsert"：切分参数改了之后片数会变，
        upsert 会把多出来的旧片留在库里（它们的内容已经不属于任何新切分），
        而检索照样能命中它们 —— 又是一类"不报错但结果错"。
        重灌一份文档本身是幂等语义："让它的片段等于这次切分的结果"。
        """
        await self.session.execute(
            delete(KnowledgeChunkRecord).where(KnowledgeChunkRecord.doc_id == doc_id)
        )
        for chunk_no, content, start, end, embedding in chunks:
            if len(embedding) != VECTOR_DIM:
                # 早失败、说清原因：维度不对时数据库报的是
                # "expected 256 dimensions, not N"，那句话不告诉你维度是哪来的
                raise ValueError(
                    f"向量维度 {len(embedding)} 与列定义 {VECTOR_DIM} 不一致"
                    "（domain/embedding.VECTOR_DIM 与迁移里的 vector(N) 必须一起改）"
                )
            self.session.add(
                KnowledgeChunkRecord(
                    doc_id=doc_id,
                    chunk_no=chunk_no,
                    content=content,
                    start_offset=start,
                    end_offset=end,
                    embedding=embedding,
                )
            )
        await self.session.flush()
        return len(chunks)

    async def list_chunks(self, doc_id: uuid.UUID) -> list[KnowledgeChunkRecord]:
        """这份文档的切分结果，按片段号（管理页的"看切分结果"）。"""
        statement = (
            select(KnowledgeChunkRecord)
            .where(KnowledgeChunkRecord.doc_id == doc_id)
            .order_by(KnowledgeChunkRecord.chunk_no)
        )
        return list((await self.session.scalars(statement)).all())

    # ------------------------------------------------------------------ 检索（要害 SQL）

    async def current_doc_ids(
        self, *, now: datetime | None = None, source_key_prefix: str | None = None
    ) -> list[uuid.UUID]:
        """**当前生效版本**的文档 id 列表（每个 `source_key` 取版本最大的那一版）。

        只算 `status = READY` **且 `active = true`** 的：还在切分中的文档没有片段，
        算进来会让"检索范围"包含一个空文档（无影响但没意义）；失败的、被停用的更不该算。

        `source_key_prefix` 给了就只算这批来源键（评测用，见 `search_chunks`）。
        """
        moment = now or datetime.now(UTC)
        statement = (
            select(KnowledgeDocRecord.id)
            .where(
                KnowledgeDocRecord.status == DOC_READY,
                # 停用/归档的版本不参与检索；恢复后自动回到当前生效版本里
                KnowledgeDocRecord.active.is_(True),
                KnowledgeDocRecord.effective_from <= moment,
            )
            # DISTINCT ON 要求 ORDER BY 以它开头，第二列才是"每组取哪一条"
            .distinct(KnowledgeDocRecord.source_key)
            .order_by(KnowledgeDocRecord.source_key, KnowledgeDocRecord.version.desc())
        )
        if source_key_prefix:
            statement = statement.where(
                KnowledgeDocRecord.source_key.like(f"{source_key_prefix}%")
            )
        return list((await self.session.scalars(statement)).all())

    async def search_chunks(
        self,
        *,
        query_embedding: list[float],
        top_k: int,
        embedding_model: str | None = None,
        now: datetime | None = None,
        source_key_prefix: str | None = None,
    ) -> list[tuple[KnowledgeChunkRecord, KnowledgeDocRecord, float]]:
        """按余弦距离取最近的 `top_k` 片。返回 `(片段, 文档, 距离)`。

        `embedding_model` 给了就只在这批模型的文档里检索 —— 换模型时旧向量必须重灌，
        而混着检索的结果**不可比**（距离没有意义，排序变成噪声），且不报错。
        所以这里宁可能力弱一点（只检索当前模型），也不要给出静默变差的结果。

        `source_key_prefix` 把检索范围**缩到一批来源键**上（例如评测的 `EVAL-`）。
        它存在的理由见 `Settings.knowledge_source_prefix`：
        **门禁的分母必须是固定的**，否则"多灌了几份制度"会被读成"检索变差了"。
        语义只是 `LIKE '前缀%'`，不解析、不校验 —— 前缀里带 `_` 或 `%`
        会被 SQL 当成通配符，这是**故意不处理**的：那是内部约定的前缀，
        真需要通配语义时反而方便（也不影响"缩窄"这个安全方向）。
        """
        if len(query_embedding) != VECTOR_DIM:
            raise ValueError(f"查询向量维度 {len(query_embedding)} 应为 {VECTOR_DIM}")

        doc_ids = await self.current_doc_ids(now=now, source_key_prefix=source_key_prefix)
        if not doc_ids:
            # 一条文档都没有时**不要**走到 SQL：`= ANY('{}')` 虽然能跑，
            # 但提前返回能让上层日志里出现"没有可用文档"而不是"检索到 0 条"
            return []

        # **带 source_key 前缀时强制精确扫描**：
        # HNSW 是近似索引，`doc_id IN (...)` 的过滤在 ANN 取 top-k 之后才生效；
        # 别的语料池（例如评测的 EVALX- 长文档）会挤占候选，表现为"同一份 EVAL- 语料
        # 多灌几篇后旧题 MRR 从 0.943 掉到 0.873"——不是检索退化，是过滤+近似召回不足。
        # 评测要的是可复现的分母，不是 ANN 的吞吐；这里关掉索引扫描走精确排序。
        # 生产正常检索不带前缀，仍走 HNSW。
        if source_key_prefix is not None:
            await self.session.execute(text("SET LOCAL enable_indexscan = off"))
            await self.session.execute(text("SET LOCAL enable_bitmapscan = off"))

        statement = (
            select(
                KnowledgeChunkRecord,
                KnowledgeDocRecord,
                KnowledgeChunkRecord.embedding.cosine_distance(query_embedding).label(
                    "distance"
                ),
            )
            .join(KnowledgeDocRecord, KnowledgeChunkRecord.doc_id == KnowledgeDocRecord.id)
            .where(KnowledgeChunkRecord.doc_id.in_(doc_ids))
            # 算子必须与 HNSW 索引的 `vector_cosine_ops` 一致（见模块说明）
            .order_by(KnowledgeChunkRecord.embedding.cosine_distance(query_embedding))
            .limit(max(1, top_k))
        )
        if embedding_model is not None:
            statement = statement.where(KnowledgeDocRecord.embedding_model == embedding_model)

        rows = (await self.session.execute(statement)).all()
        return [
            (chunk, doc, float(distance))
            for chunk, doc, distance in rows
        ]

    async def candidates_hybrid(
        self,
        *,
        query_embedding: list[float],
        query_text: str,
        top_k: int,
        embedding_model: str | None = None,
        now: datetime | None = None,
        source_key_prefix: str | None = None,
        candidate_multiplier: int = CANDIDATE_MULTIPLIER,
        positive_lexical_only: bool = False,
    ) -> tuple[
        list[tuple[KnowledgeChunkRecord, KnowledgeDocRecord, float]],
        list[tuple[KnowledgeChunkRecord, KnowledgeDocRecord, float]],
    ]:
        """两路各取一批候选，返回 `(稠密名次表, 词面名次表)`，各自 `(片段, 文档, 余弦)`。

        **这里不融合、不排序融合分** —— RRF 在
        `domain/retrieval_fusion.reciprocal_rank_fusion`（纯函数、有单测），
        由用例层按名次相加后取 `top_k`。这样"权重/常数写错"能在单测里被抓住，
        而不是变成一句 SQL 里的魔法算术。

        为什么是"两路各取一批"而不是"先稠密再重排"：重排只能从已召回的
        那批里挑，**编号被向量看漏时它压根不在召回集里**，补不回来。

        两路都返回余弦，是为了让对外分数只有一个口径：
        排序用名次（RRF），阈值仍用余弦（`min_score` 是在余弦上标定的）。
        否则词面召回的片会没有分数，只能给 0 —— 然后被阈值全拒掉。
        """
        if len(query_embedding) != VECTOR_DIM:
            raise ValueError(f"查询向量维度 {len(query_embedding)} 应为 {VECTOR_DIM}")

        pool = max(1, top_k) * max(1, candidate_multiplier)
        dense = [
            (chunk, doc, 1.0 - distance)
            for chunk, doc, distance in await self.search_chunks(
                query_embedding=query_embedding,
                top_k=pool,
                embedding_model=embedding_model,
                now=now,
                source_key_prefix=source_key_prefix,
            )
        ]
        lexical = await self.search_chunks_lexical(
            query_embedding=query_embedding,
            query_text=query_text,
            top_k=pool,
            embedding_model=embedding_model,
            now=now,
            source_key_prefix=source_key_prefix,
            positive_only=positive_lexical_only,
        )
        return dense, lexical

    async def search_chunks_lexical(
        self,
        *,
        query_embedding: list[float],
        query_text: str,
        top_k: int,
        embedding_model: str | None = None,
        now: datetime | None = None,
        source_key_prefix: str | None = None,
        positive_only: bool = False,
    ) -> list[tuple[KnowledgeChunkRecord, KnowledgeDocRecord, float]]:
        """词面通道：按 `pg_trgm` 的 `similarity()` 排序，返回 `(片段, 文档, 余弦)`。

        只用来**补候选**（编号、专名、条款号），不单独作为"相关"的判据：
        短中文问句的 trigram 相似度普遍很低（0.05–0.3），
        拿它当阈值会把正常问题全拒掉 —— 所以分数仍给余弦。
        """
        if len(query_embedding) != VECTOR_DIM:
            raise ValueError(f"查询向量维度 {len(query_embedding)} 应为 {VECTOR_DIM}")
        doc_ids = await self.current_doc_ids(now=now, source_key_prefix=source_key_prefix)
        if not doc_ids:
            return []
        distance = KnowledgeChunkRecord.embedding.cosine_distance(query_embedding)
        similarity = func.similarity(KnowledgeChunkRecord.content, query_text)
        statement = (
            select(
                KnowledgeChunkRecord,
                KnowledgeDocRecord,
                1.0 - distance,
            )
            .join(KnowledgeDocRecord, KnowledgeChunkRecord.doc_id == KnowledgeDocRecord.id)
            .where(KnowledgeChunkRecord.doc_id.in_(doc_ids))
            .order_by(similarity.desc())
            .limit(max(1, top_k))
        )
        if positive_only:
            statement = statement.where(similarity > 0)
        if embedding_model is not None:
            statement = statement.where(KnowledgeDocRecord.embedding_model == embedding_model)

        rows = (await self.session.execute(statement)).all()
        return [(chunk, doc, float(cosine)) for chunk, doc, cosine in rows]

    async def delete_docs_of_source(self, source_key: str) -> int:
        """删掉这份制度的**全部版本**（片段随之 CASCADE）。

        只在测试清理与运维路径用：正常流程里制度是**追加版本**，不是删除。
        留着这个方法是因为"传错了、要撤掉"确实会发生，
        而删文档必须有明确的入口（不能让运维去手写 SQL）。
        """
        result = await self.session.execute(
            delete(KnowledgeDocRecord)
            .where(KnowledgeDocRecord.source_key == source_key)
            .returning(KnowledgeDocRecord.id)
        )
        return len(list(result.scalars().all()))

    # ------------------------------------------------------------------ 会话与消息

    async def create_session(
        self, *, user_id: uuid.UUID, title: str
    ) -> ChatSessionRecord:
        record = ChatSessionRecord(user_id=user_id, title=title[:200])
        self.session.add(record)
        await self.session.flush()
        return record

    async def get_session(self, session_id: uuid.UUID) -> ChatSessionRecord | None:
        return await self.session.get(ChatSessionRecord, session_id)

    async def update_draft_state(
        self, *, session_id: uuid.UUID, state: dict[str, Any] | None
    ) -> bool:
        """更新同一会话的显式建单状态；普通问答不触碰该字段。"""
        statement = (
            update(ChatSessionRecord)
            .where(ChatSessionRecord.id == session_id)
            .values(draft_state=state)
            .returning(ChatSessionRecord.id)
            .execution_options(synchronize_session=False)
        )
        return (await self.session.execute(statement)).scalar_one_or_none() is not None

    async def list_sessions(self, *, user_id: uuid.UUID) -> list[ChatSessionRecord]:
        """**只列自己的会话**。不做"管理员能看所有人的问答"——
        问答内容里可能有业务信息，而"谁能看谁问过什么"是要单独设计的口径，
        不该顺手放开。"""
        statement = (
            select(ChatSessionRecord)
            .where(ChatSessionRecord.user_id == user_id)
            .order_by(ChatSessionRecord.created_at.desc())
        )
        return list((await self.session.scalars(statement)).all())

    async def next_seq(self, session_id: uuid.UUID) -> int:
        statement = select(func.coalesce(func.max(ChatMessageRecord.seq), 0)).where(
            ChatMessageRecord.session_id == session_id
        )
        return int((await self.session.scalars(statement)).one()) + 1

    async def append_message(
        self,
        *,
        session_id: uuid.UUID,
        role: str,
        content: str,
        seq: int,
        sources: list[dict[str, Any]] | None = None,
        citation_problems: list[str] | None = None,
        support_details: list[dict[str, Any]] | None = None,
        support_rate: float | None = None,
        top_score: float | None = None,
        # ---- 可观测：延迟与成本。**全部可空** —— 拿不到就是 `None`（未知），
        # 不是 0。理由见 `records/knowledge.py` 与 `domain/cost.py` 的口径说明。
        retrieval_ms: int | None = None,
        model_ms: int | None = None,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        estimated_cost_micros: int | None = None,
        used_model: bool = False,
        prompt_version: str | None = None,
        answer_type: str | None = None,
    ) -> ChatMessageRecord:
        if role not in (ROLE_USER, ROLE_ASSISTANT):
            raise ValueError(f"未知的消息角色：{role}")
        record = ChatMessageRecord(
            session_id=session_id,
            role=role,
            content=content,
            seq=seq,
            sources=sources,
            citation_problems=citation_problems,
            support_details=support_details,
            support_rate=support_rate,
            top_score=top_score,
            retrieval_ms=retrieval_ms,
            model_ms=model_ms,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            estimated_cost_micros=estimated_cost_micros,
            used_model=used_model,
            prompt_version=prompt_version,
            answer_type=answer_type,
        )
        self.session.add(record)
        await self.session.flush()
        return record

    @staticmethod
    def _references_doc(doc_id: uuid.UUID):
        return ChatMessageRecord.sources.contains([{"doc_id": str(doc_id)}])

    async def count_message_references(self, doc_id: uuid.UUID) -> int:
        """有多少条助手回答引用了这份精确文档。

        一条回答引用同一文档的多个片段仍只算 **1 条回答**。这里按不可变快照里的
        `doc_id` 过滤，因此同一 `source_key` 的其他版本不会混入。
        """
        statement = select(func.count(ChatMessageRecord.id)).where(
            ChatMessageRecord.role == ROLE_ASSISTANT,
            self._references_doc(doc_id),
        )
        return int((await self.session.scalars(statement)).one())

    async def recent_message_references(
        self, doc_id: uuid.UUID, *, limit: int
    ) -> list[tuple[ChatMessageRecord, str | None]]:
        """最近的引用回答及对应问题；按回答时间倒序。

        问题取同一会话中紧邻回答之前的用户消息。异常历史若没有配对问题，
        仍返回该回答，但问题为 `None` —— 反查不应因一条坏数据整体失败。
        """
        assistant = aliased(ChatMessageRecord)
        question = aliased(ChatMessageRecord)
        statement = (
            select(assistant, question.content)
            .outerjoin(
                question,
                and_(
                    question.session_id == assistant.session_id,
                    question.seq == assistant.seq - 1,
                    question.role == ROLE_USER,
                ),
            )
            .where(
                assistant.role == ROLE_ASSISTANT,
                assistant.sources.contains([{"doc_id": str(doc_id)}]),
            )
            .order_by(assistant.created_at.desc(), assistant.seq.desc())
            .limit(limit)
        )
        rows = (await self.session.execute(statement)).all()
        return [(row[0], row[1]) for row in rows]

    async def list_messages(self, session_id: uuid.UUID) -> list[ChatMessageRecord]:
        statement = (
            select(ChatMessageRecord)
            .where(ChatMessageRecord.session_id == session_id)
            .order_by(ChatMessageRecord.seq)
        )
        return list((await self.session.scalars(statement)).all())

    async def memory_user_messages(
        self,
        session_id: uuid.UUID,
        *,
        before_seq: int,
        limit: int = 50,
    ) -> list[ChatMessageRecord]:
        """取当前序号之前的用户消息，供会话级长期记忆提示（不进入稳定前缀）。"""
        bounded = max(1, min(limit, 100))
        statement = (
            select(ChatMessageRecord)
            .where(
                ChatMessageRecord.session_id == session_id,
                ChatMessageRecord.role == ROLE_USER,
                ChatMessageRecord.seq < before_seq,
            )
            .order_by(ChatMessageRecord.seq.desc())
            .limit(bounded)
        )
        return list((await self.session.scalars(statement)).all())

    async def recent_messages(
        self, session_id: uuid.UUID, *, limit: int
    ) -> list[ChatMessageRecord]:
        """只从数据库取最近 N 条，再恢复正序；长会话不再全量回传。"""

        bounded_limit = max(1, min(limit, 100))
        latest_ids = (
            select(ChatMessageRecord.id)
            .where(ChatMessageRecord.session_id == session_id)
            .order_by(ChatMessageRecord.seq.desc())
            .limit(bounded_limit)
            .subquery()
        )
        statement = (
            select(ChatMessageRecord)
            .join(latest_ids, ChatMessageRecord.id == latest_ids.c.id)
            .order_by(ChatMessageRecord.seq)
        )
        return list((await self.session.scalars(statement)).all())

    async def visible_assistant_message(
        self, *, message_id: uuid.UUID, user_id: uuid.UUID
    ) -> ChatMessageRecord | None:
        """只返回当前用户会话中的助手回答；其他消息一律视同不存在。"""
        statement = (
            select(ChatMessageRecord)
            .join(
                ChatSessionRecord,
                ChatSessionRecord.id == ChatMessageRecord.session_id,
            )
            .where(
                ChatMessageRecord.id == message_id,
                ChatMessageRecord.role == ROLE_ASSISTANT,
                ChatSessionRecord.user_id == user_id,
            )
        )
        return (await self.session.scalars(statement)).one_or_none()

    async def upsert_feedback(
        self,
        *,
        message_id: uuid.UUID,
        user_id: uuid.UUID,
        rating: int,
        comment: str | None,
    ) -> ChatFeedbackRecord:
        """写同一用户对同一回答的唯一有效反馈；重复评价是覆盖。"""
        statement = (
            pg_insert(ChatFeedbackRecord)
            .values(
                message_id=message_id,
                user_id=user_id,
                rating=rating,
                comment=comment,
            )
            .on_conflict_do_update(
                index_elements=[
                    ChatFeedbackRecord.message_id,
                    ChatFeedbackRecord.user_id,
                ],
                set_={
                    "rating": rating,
                    "comment": comment,
                    "updated_at": func.now(),
                },
            )
            .returning(ChatFeedbackRecord)
        )
        record = (await self.session.execute(statement)).scalar_one()
        await self.session.flush()
        return record

    async def list_bad_cases(
        self,
        *,
        session_id: uuid.UUID | None = None,
        limit: int,
        offset: int,
    ) -> tuple[list[tuple[Any, ChatMessageRecord, ChatSessionRecord, str]], int]:
        """管理端坏例池：只列差评，按更新时间倒序。"""
        question = aliased(ChatMessageRecord)
        conditions = [ChatFeedbackRecord.rating == -1]
        if session_id is not None:
            conditions.append(ChatMessageRecord.session_id == session_id)
        base = (
            select(
                ChatFeedbackRecord,
                ChatMessageRecord,
                ChatSessionRecord,
                question.content,
            )
            .join(
                ChatMessageRecord,
                ChatMessageRecord.id == ChatFeedbackRecord.message_id,
            )
            .join(
                ChatSessionRecord,
                ChatSessionRecord.id == ChatMessageRecord.session_id,
            )
            .outerjoin(
                question,
                and_(
                    question.session_id == ChatMessageRecord.session_id,
                    question.seq == ChatMessageRecord.seq - 1,
                    question.role == ROLE_USER,
                ),
            )
            .where(*conditions)
        )
        total_statement = select(func.count()).select_from(base.subquery())
        total = int((await self.session.scalars(total_statement)).one())
        rows_statement = (
            base.order_by(ChatFeedbackRecord.updated_at.desc())
            .offset(offset)
            .limit(limit)
        )
        rows = (await self.session.execute(rows_statement)).all()
        return [tuple(row) for row in rows], total

    # ------------------------------------------------------------------ 运维

    async def source_keys(self) -> list[str]:
        """库里现有的 `source_key`（测试清理与"这份制度传过没有"的判断）。"""
        statement = select(KnowledgeDocRecord.source_key).distinct()
        return list((await self.session.scalars(statement)).all())
