"""payment refunds for M16 (退款冲正 + 反向流水)

Revision ID: a17c40f8b26e
Revises: e8f2b7a10c43
Create Date: 2026-10-19 20:40:00.000000

三处 schema 变化，都是为了同一件事：**退款要能多次发生、且账不能负**。

1. `payments.refunded_fen`（累计已退）+ CHECK `refunded_fen <= amount`。
   状态列新增 `REFUNDED` —— 但它是"退满了"的摘要，不是"钱没付过"。
   **`PAID` 的语义不变**：部分退款时状态仍是 `PAID`，金额看 `refunded_fen`。

2. `payment_refunds`：一次退款一行（金额/原因/谁退的/什么时候）。
   `payments.refunded_fen` 只有累计数，回答不了"哪几笔、为什么"。

3. `budget_transactions` 的 `UNIQUE(request_id, kind)` 改成**部分唯一索引**
   （`WHERE kind <> 'REFUND'`）：其余三类仍是"每种最多一条"，
   而退款必须能累积多行 —— 账本只追加，改行会让"当时退了多少"消失。
   CHECK 里的类型清单同时加上 `REFUND`。

⚠️ 降级会把退款流水删掉（表被 drop）。有退款数据的库不应降级，
`downgrade()` 里先删表再恢复旧约束，顺序不能反 —— 否则旧约束会先撞上多行退款。
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a17c40f8b26e"
down_revision: Union[str, Sequence[str], None] = "e8f2b7a10c43"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_PAYMENT_STATUSES = ("PENDING", "PAID", "FAILED", "REFUNDED")
_BUDGET_TX_KINDS = ("RESERVE", "RELEASE", "SPEND", "REFUND")


def _quoted(values: Sequence[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def upgrade() -> None:
    """Upgrade schema."""
    # ---- 1. 付款单：累计已退额 + 退满状态 ----
    op.add_column(
        "payments",
        sa.Column("refunded_fen", sa.BigInteger(), nullable=False, server_default="0"),
    )
    op.create_check_constraint(
        "ck_payment_refund_window",
        "payments",
        "refunded_fen >= 0 AND refunded_fen <= amount",
    )
    op.drop_constraint("ck_payment_status_known", "payments", type_="check")
    op.create_check_constraint(
        "ck_payment_status_known",
        "payments",
        f"status IN ({_quoted(_PAYMENT_STATUSES)})",
    )

    # ---- 2. 退款流水 ----
    op.create_table(
        "payment_refunds",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("payment_id", sa.UUID(), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("reason", sa.String(length=200), nullable=True),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint("amount > 0", name="ck_refund_amount_positive"),
        sa.ForeignKeyConstraint(["payment_id"], ["payments.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_payment_refunds_payment_created", "payment_refunds", ["payment_id", "created_at"]
    )

    # ---- 3. 预算流水：放开 REFUND 的唯一性 ----
    op.drop_constraint("ck_budget_tx_kind_known", "budget_transactions", type_="check")
    op.create_check_constraint(
        "ck_budget_tx_kind_known",
        "budget_transactions",
        f"kind IN ({_quoted(_BUDGET_TX_KINDS)})",
    )
    op.drop_constraint("uq_budget_tx_request_kind", "budget_transactions", type_="unique")
    op.create_index(
        "uq_budget_tx_request_kind",
        "budget_transactions",
        ["request_id", "kind"],
        unique=True,
        postgresql_where=sa.text("kind <> 'REFUND'"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    # 先删退款表，否则下面恢复"每种流水唯一"时，多行 REFUND 会让约束建不起来
    op.drop_index("ix_payment_refunds_payment_created", table_name="payment_refunds")
    op.drop_table("payment_refunds")

    op.drop_index("uq_budget_tx_request_kind", table_name="budget_transactions")
    op.create_unique_constraint(
        "uq_budget_tx_request_kind", "budget_transactions", ["request_id", "kind"]
    )
    op.drop_constraint("ck_budget_tx_kind_known", "budget_transactions", type_="check")
    op.create_check_constraint(
        "ck_budget_tx_kind_known",
        "budget_transactions",
        f"kind IN ({_quoted(_BUDGET_TX_KINDS[:3])})",
    )

    op.drop_constraint("ck_payment_status_known", "payments", type_="check")
    op.create_check_constraint(
        "ck_payment_status_known",
        "payments",
        f"status IN ({_quoted(_PAYMENT_STATUSES[:3])})",
    )
    op.drop_constraint("ck_payment_refund_window", "payments", type_="check")
    op.drop_column("payments", "refunded_fen")
