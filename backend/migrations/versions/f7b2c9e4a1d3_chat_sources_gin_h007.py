"""chat_messages.sources 按 doc_id 反查的 GIN 索引（H-007）

Revision ID: f7b2c9e4a1d3
Revises: b3e8f1a6c9d2
Create Date: 2026-11-27

`sources` 是回答当时不可变的 JSONB 快照。管理员归档一份制度前需要知道
“被多少条历史回答引用”；`jsonb_path_ops` 正好支撑 `sources @> ...`。
不拆引用表，也不改变问答写路径。
"""

from collections.abc import Sequence

from alembic import op

revision: str = "f7b2c9e4a1d3"
down_revision: str | Sequence[str] | None = "b3e8f1a6c9d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_chat_messages_sources_gin",
        "chat_messages",
        ["sources"],
        postgresql_using="gin",
        postgresql_ops={"sources": "jsonb_path_ops"},
    )


def downgrade() -> None:
    op.drop_index("ix_chat_messages_sources_gin", table_name="chat_messages")
