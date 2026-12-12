"""为 chat_sessions 增加显式建单引导状态（I-03）。"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c9d8e7f6a5b4"
down_revision: str | Sequence[str] | None = "b8c1d2e3f4a5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "chat_sessions",
        sa.Column("draft_state", postgresql.JSONB(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("chat_sessions", "draft_state")
