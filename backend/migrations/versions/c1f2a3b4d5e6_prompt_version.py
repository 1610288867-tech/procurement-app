"""prompt_version for chat_messages / agent_runs（阶段 11）

Revision ID: c1f2a3b4d5e6
Revises: f4b2c9d17e60
Create Date: 2026-11-06 21:00:00.000000

记录“这条回答/这次 Agent 运行用了哪版 Prompt”。
旧数据为 NULL（当时没有版本概念），不改变任何现有行为。
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c1f2a3b4d5e6"
down_revision: Union[str, Sequence[str], None] = "f4b2c9d17e60"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "chat_messages",
        sa.Column("prompt_version", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "agent_runs",
        sa.Column("prompt_version", sa.String(length=32), nullable=True),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("agent_runs", "prompt_version")
    op.drop_column("chat_messages", "prompt_version")
