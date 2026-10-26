"""混合检索的集成测试（阶段 3）：**两路候选真的各自起作用吗**。

为什么必须打到真库：`similarity()` 是 `pg_trgm` 的函数，
换成内存里的假实现就测不到"扩展有没有装、表达式写没写对"。
RRF 算术在 `tests/test_retrieval_fusion.py`（纯函数），排序在用例层，不重复。

设计：造两片内容，让**两种通道给出相反的排序**
- 稠密通道：A 的向量与查询几乎同向（余弦 1.0），B 只有 0.85；
- 词面通道：查询里带编号 `E-2026-0007`，只有 B 的正文里有它。
于是 `search_chunks` 把 A 排前面、`search_chunks_lexical` 把 B 排前面 ——
这正是"只重排补不回来"的情形（编号压根不在稠密召回里）。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import text

from app.database import SessionFactory
from app.domain.embedding import VECTOR_DIM
from app.domain.retrieval_fusion import reciprocal_rank_fusion
from app.infrastructure.repositories.knowledge_repo import KnowledgeRepository

pytestmark = pytest.mark.integration

SOURCE_KEY = "T-HYBRID-TEST"
MODEL = "test-embedding"
QUESTION = "E 2026 0007 质保金"
DIM = VECTOR_DIM


def _dense_vector(second_weight: float = 1.0) -> list[float]:
    """第一个分量为主、第二个分量补足单位长度 —— 余弦可控。"""
    vector = [0.0] * DIM
    vector[0] = second_weight
    vector[1] = (1.0 - second_weight * second_weight) ** 0.5
    return vector


async def _any_user_id() -> uuid.UUID:
    async with SessionFactory() as session:
        user_id = (await session.execute(text("select id from users limit 1"))).scalar_one_or_none()
    if user_id is None:  # pragma: no cover - 集成测试环境总有种子管理员
        raise RuntimeError("库里没有账号，无法建文档（需要种子数据）")
    return uuid.UUID(str(user_id))


@pytest.fixture(name="hybrid_doc")
async def _hybrid_doc() -> uuid.UUID:
    """建一份两片的文档；结束时按 source_key 删干净。"""
    uploaded_by = await _any_user_id()
    async with SessionFactory() as session:
        repo = KnowledgeRepository(session)
        await repo.delete_docs_of_source(SOURCE_KEY)
        doc = await repo.create_doc(
            source_key=SOURCE_KEY,
            title="混合检索测试制度",
            version=1,
            effective_from=datetime.now(UTC),
            storage_key=None,
            filename="hybrid.txt",
            content_type="text/plain",
            content="甲。乙。",
            embedding_model=MODEL,
            uploaded_by=uploaded_by,
        )
        await repo.replace_chunks(
            doc.id,
            [
                # A：与查询同向（余弦 1.0），但正文里没有那个编号
                (0, "采购金额超过十万元的，应当公开招标。", 0, 18, _dense_vector(1.0)),
                # B：余弦 0.85，但正文里有查询要的编号
                (1, "工程编号 E-2026-0007 的质保金为百分之五。", 19, 40, _dense_vector(0.85)),
            ],
        )
        await repo.mark_ready(doc.id)
        await session.commit()
    yield doc.id
    async with SessionFactory() as session:
        repo = KnowledgeRepository(session)
        await repo.delete_docs_of_source(SOURCE_KEY)
        await session.commit()


async def test_dense_channel_ranks_by_cosine(hybrid_doc: uuid.UUID) -> None:
    async with SessionFactory() as session:
        repo = KnowledgeRepository(session)
        rows = await repo.search_chunks(
            query_embedding=_dense_vector(1.0), top_k=5, embedding_model=MODEL
        )
    assert [chunk.chunk_no for chunk, _doc, _distance in rows][:2] == [0, 1]


async def test_lexical_channel_finds_the_identifier(hybrid_doc: uuid.UUID) -> None:
    async with SessionFactory() as session:
        repo = KnowledgeRepository(session)
        rows = await repo.search_chunks_lexical(
            query_embedding=_dense_vector(1.0),
            query_text=QUESTION,
            top_k=5,
            embedding_model=MODEL,
        )
    assert [chunk.chunk_no for chunk, _doc, _cosine in rows][:2] == [1, 0]
    # 词面通道也要带余弦：否则它召回的片没有分数，会被阈值全拒掉
    assert rows[0][2] == pytest.approx(0.85, abs=1e-6)


async def test_hybrid_returns_two_rankings_that_disagree(hybrid_doc: uuid.UUID) -> None:
    async with SessionFactory() as session:
        repo = KnowledgeRepository(session)
        dense, lexical = await repo.candidates_hybrid(
            query_embedding=_dense_vector(1.0), query_text=QUESTION, top_k=5, embedding_model=MODEL
        )
    assert [chunk.chunk_no for chunk, _doc, _cosine in dense][:2] == [0, 1]
    assert [chunk.chunk_no for chunk, _doc, _cosine in lexical][:2] == [1, 0]

    fused = reciprocal_rank_fusion(
        [
            [str(chunk.id) for chunk, _doc, _cosine in dense],
            [str(chunk.id) for chunk, _doc, _cosine in lexical],
        ]
    )
    # 两路名次互补（1/2 与 2/1）时 RRF 分数相等，**平手按 id 排序** ——
    # 这里只断言"两片都进了融合结果"，名次平手不是缺陷（确定性在单测里）。
    assert {chunk_id for chunk_id, _score in fused} == {
        str(chunk.id) for chunk, _doc, _cosine in dense
    }


async def test_hybrid_respects_source_prefix_scope(hybrid_doc: uuid.UUID) -> None:
    """范围前缀缩窄后不应命中本测试文档（评测靠它固定分母）。"""
    async with SessionFactory() as session:
        repo = KnowledgeRepository(session)
        dense, lexical = await repo.candidates_hybrid(
            query_embedding=_dense_vector(1.0),
            query_text=QUESTION,
            top_k=5,
            embedding_model=MODEL,
            source_key_prefix="SOMETHING-ELSE-",
        )
    assert dense == []
    assert lexical == []
