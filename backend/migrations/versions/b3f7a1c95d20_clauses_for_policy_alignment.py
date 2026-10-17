"""clauses for policy alignment (A′ 第二步)

Revision ID: b3f7a1c95d20
Revises: d0223fe41315
Create Date: 2026-10-17 17:35:00.000000

============================ 为什么这条是手写的，不是 autogenerate ============================
因为 `clauses` 上有一条**部分唯一索引**：

    CREATE UNIQUE INDEX uq_clauses_active_confirmed ON clauses (clause_key)
      WHERE effective_to IS NULL AND confirmed_at IS NOT NULL

`alembic revision --autogenerate` 对 `postgresql_where` 的支持视版本而定，
而**这条索引是这个表的关键约束**（"同一条款同时只有一版生效"）。
漏了它的后果不是报错，而是"两次抽取造出两条同时生效的条款，
偏差报告按哪条判都能自圆其说" —— 属于静默的归因错误。

手写的另一个好处：autogenerate 每次都会夹带 `knowledge_chunks.embedding`
那条无关的 NOT NULL 改动（见 `d0223fe41315` 的说明），手写就没有这个噪音。
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "b3f7a1c95d20"
down_revision: Union[str, Sequence[str], None] = "d0223fe41315"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "clauses",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("clause_key", sa.String(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column(
            "effective_from",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("effective_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("source_chunk_id", sa.UUID(), nullable=True),
        sa.Column("source_doc_id", sa.UUID(), nullable=True),
        sa.Column("source_doc_version", sa.Integer(), nullable=True),
        sa.Column("source_quote", sa.Text(), nullable=False),
        sa.Column("requirement", sa.Text(), nullable=False),
        sa.Column("exceptions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("condition", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "required_roles", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column("evidence", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("testable", sa.Boolean(), nullable=False),
        sa.Column("testable_reason", sa.Text(), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("confirmed_by", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(confirmed_at IS NULL) = (confirmed_by IS NULL)",
            name="ck_clauses_confirmed_pair",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(condition) = 'object'", name="ck_clauses_condition_object"
        ),
        sa.CheckConstraint(
            "effective_to IS NULL OR effective_to > effective_from",
            name="ck_clauses_effective_window",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(required_roles) = 'array'", name="ck_clauses_roles_array"
        ),
        sa.CheckConstraint("version >= 1", name="ck_clauses_version_positive"),
        sa.ForeignKeyConstraint(["confirmed_by"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["source_chunk_id"], ["knowledge_chunks.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("clause_key", "version", name="uq_clauses_key_version"),
    )
    #: **"同一条款同时只有一版生效"** —— 见文件头说明。
    op.create_index(
        "uq_clauses_active_confirmed",
        "clauses",
        ["clause_key"],
        unique=True,
        postgresql_where=sa.text("effective_to IS NULL AND confirmed_at IS NOT NULL"),
    )
    op.create_index("ix_clauses_effective", "clauses", ["effective_from", "effective_to"])
    op.create_index("ix_clauses_doc", "clauses", ["source_doc_id"])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_clauses_doc", table_name="clauses")
    op.drop_index("ix_clauses_effective", table_name="clauses")
    op.drop_index("uq_clauses_active_confirmed", table_name="clauses")
    op.drop_table("clauses")
