"""聊天回答加「回答类型」列（2C.6 / #35 + E6，2026-12-22）

Revision ID: b5d6e7f8a9c0
Revises: a9c1d2e3f4b5
Create Date: 2026-12-22

之前 `ai_metrics` 只能靠 `used_model=False` 反推"拒答"——
闲聊、追问、抽取降级全是 False，全被算进拒答，指标长期虚高。
落一列显式的类型（回答/抽取降级/拒答/追问/闲聊/表单引导/失败），
指标按列统计。旧记录保持 NULL：统计时回落到旧启发式，不猜类型。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b5d6e7f8a9c0"
down_revision: str | Sequence[str] | None = "a9c1d2e3f4b5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: 与 `app.domain.ai_metrics.ANSWER_TYPES` 保持一致（新增类型两边同步改）
ANSWER_TYPES = (
    "ANSWER",
    "EXTRACTIVE",
    "REFUSAL",
    "FOLLOWUP",
    "SMALLTALK",
    "DRAFT_GUIDANCE",
    "FAILURE",
)

_CHECK = "ck_chat_messages_answer_type_known"


def upgrade() -> None:
    op.add_column(
        "chat_messages",
        sa.Column("answer_type", sa.String(16), nullable=True),
    )
    op.create_check_constraint(
        _CHECK,
        "chat_messages",
        "answer_type IS NULL OR answer_type IN ("
        + ", ".join(f"'{item}'" for item in ANSWER_TYPES)
        + ")",
    )


def downgrade() -> None:
    op.drop_constraint(_CHECK, "chat_messages", type_="check")
    op.drop_column("chat_messages", "answer_type")
