"""hybrid retrieval: pg_trgm extension + trigram index on chunk content (stage 3)

Revision ID: d8a4e71c2f36
Revises: c9d31e5a8f04
Create Date: 2026-10-26

为什么要有这条迁移：
- 混合检索的词面通道用 `similarity(content, :q)`，它由 `pg_trgm` 提供；
  没装扩展时 SQL 直接报 `function similarity(text, unknown) does not exist`，
  而不是"静默变差" —— 但**迁移比运行时报错更早**地暴露它，代价也更小。
- GIN trigram 索引让"语料变大后先按词面过滤"这条路留着；
  在当前几十份制度下查询计划未必用它（`similarity()` 是逐行算分的），
  这属于**已知的、刻意的**取舍，见 DECISIONS 阶段 3 一节。

回滚只删索引、**不删扩展**：同一数据库里别的功能可能已经在用它，
删扩展会连带删掉依赖它的索引（`DROP EXTENSION ... CASCADE` 才彻底，
而那会静默影响别的对象）。
"""

from __future__ import annotations

from alembic import op

revision = "d8a4e71c2f36"
down_revision = "c9d31e5a8f04"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.create_index(
        "ix_knowledge_chunks_content_trgm",
        "knowledge_chunks",
        ["content"],
        postgresql_using="gin",
        postgresql_ops={"content": "gin_trgm_ops"},
    )


def downgrade() -> None:
    op.drop_index("ix_knowledge_chunks_content_trgm", table_name="knowledge_chunks")
