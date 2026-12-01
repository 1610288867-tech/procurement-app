"""Agent 运行单调版本，防止旧 Worker 晚写回

Revision ID: d7a1c2e3f4b5
Revises: 9d1e7a6b4c20
Create Date: 2026-11-28
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d7a1c2e3f4b5"
down_revision: str | Sequence[str] | None = "9d1e7a6b4c20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "agent_runs",
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    )


def downgrade() -> None:
    op.drop_column("agent_runs", "version")
