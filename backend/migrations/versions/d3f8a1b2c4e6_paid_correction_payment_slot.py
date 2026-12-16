"""已付款错票纠错：REFUNDED 不再占用唯一有效付款槽。

Revision ID: d3f8a1b2c4e6
Revises: a1b2c3d4e5f6
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d3f8a1b2c4e6"
down_revision: str | None = "a1b2c3d4e5f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_index("uq_payment_active", table_name="payments")
    op.create_index(
        "uq_payment_active",
        "payments",
        ["request_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('PENDING', 'PAID')"),
    )
    op.drop_index("uq_budget_tx_request_kind", table_name="budget_transactions")
    op.create_index(
        "uq_budget_tx_request_kind",
        "budget_transactions",
        ["request_id", "kind"],
        unique=True,
        postgresql_where=sa.text("kind IN ('RESERVE', 'RELEASE')"),
    )


def downgrade() -> None:
    op.drop_index("uq_budget_tx_request_kind", table_name="budget_transactions")
    op.create_index(
        "uq_budget_tx_request_kind",
        "budget_transactions",
        ["request_id", "kind"],
        unique=True,
        postgresql_where=sa.text("kind <> 'REFUND'"),
    )
    op.drop_index("uq_payment_active", table_name="payments")
    op.create_index(
        "uq_payment_active",
        "payments",
        ["request_id"],
        unique=True,
        postgresql_where=sa.text("status <> 'FAILED'"),
    )
