"""持久 Agent 任务队列与只追加任务事件。

Revision ID: e4f9a2b3c5d7
Revises: d3f8a1b2c4e6
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e4f9a2b3c5d7"
down_revision: str | None = "d3f8a1b2c4e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUSES = (
    "CANCELLED",
    "CANCELLING",
    "FAILED",
    "QUEUED",
    "RUNNING",
    "SUCCEEDED",
    "TIMEOUT",
    "WAITING_INPUT",
)


def upgrade() -> None:
    op.create_table(
        "agent_tasks",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "actor_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("claimed_by", sa.String(length=120), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        sa.Column("failure_reason", sa.String(length=500), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("attempts >= 0", name="ck_agent_task_attempts_non_negative"),
        sa.CheckConstraint(
            "max_attempts > 0", name="ck_agent_task_max_attempts_positive"
        ),
        sa.CheckConstraint(
            "attempts <= max_attempts", name="ck_agent_task_attempt_window"
        ),
        sa.CheckConstraint(
            "status IN (" + ", ".join(f"'{item}'" for item in STATUSES) + ")",
            name="ck_agent_task_status_known",
        ),
    )
    op.create_index(
        "ix_agent_tasks_actor_status_created",
        "agent_tasks",
        ["actor_id", "status", "created_at"],
    )
    op.create_index(
        "ix_agent_tasks_status_lease", "agent_tasks", ["status", "lease_until"]
    )
    op.create_table(
        "agent_task_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "task_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("agent_tasks.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "seq", sa.BigInteger(), sa.Identity(start=1), nullable=False
        ),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("from_status", sa.String(length=16), nullable=True),
        sa.Column("to_status", sa.String(length=16), nullable=True),
        sa.Column(
            "actor_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_agent_task_events_task_seq", "agent_task_events", ["task_id", "seq"]
    )


def downgrade() -> None:
    op.drop_index(
        "ix_agent_task_events_task_seq", table_name="agent_task_events"
    )
    op.drop_table("agent_task_events")
    op.drop_index("ix_agent_tasks_status_lease", table_name="agent_tasks")
    op.drop_index(
        "ix_agent_tasks_actor_status_created", table_name="agent_tasks"
    )
    op.drop_table("agent_tasks")
