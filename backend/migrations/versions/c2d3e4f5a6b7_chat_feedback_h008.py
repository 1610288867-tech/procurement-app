"""chat feedback and bad-case pool (H-008)

Revision ID: c2d3e4f5a6b7
Revises: b7e4c90d2a61
Create Date: 2026-12-12 10:00:00.000000

只新增反馈表：回答与业务事件不改动；一人一票由唯一约束守卫。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c2d3e4f5a6b7"
down_revision: str | Sequence[str] | None = "b7e4c90d2a61"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "chat_feedback",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("message_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("rating", sa.SmallInteger(), nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("rating IN (-1, 1)", name="ck_chat_feedback_rating_known"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("message_id", "user_id", name="uq_chat_feedback_once"),
    )
    op.create_index(
        "ix_chat_feedback_rating_created",
        "chat_feedback",
        ["rating", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_chat_feedback_rating_created", table_name="chat_feedback"
    )
    op.drop_table("chat_feedback")
