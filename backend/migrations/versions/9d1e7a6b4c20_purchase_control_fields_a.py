"""采购内控深化批次 A：单位、交期与定标理由

Revision ID: 9d1e7a6b4c20
Revises: f7b2c9e4a1d3
Create Date: 2026-11-28
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import date

import sqlalchemy as sa
from alembic import op

revision: str = "9d1e7a6b4c20"
down_revision: str | Sequence[str] | None = "f7b2c9e4a1d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("purchase_requests", sa.Column("needed_on", sa.Date(), nullable=True))
    op.add_column("purchase_items", sa.Column("unit", sa.String(length=20), nullable=True))
    op.add_column(
        "purchase_orders", sa.Column("promised_on", sa.Date(), nullable=True)
    )
    op.add_column(
        "purchase_order_lines",
        sa.Column("unit", sa.String(length=20), nullable=True),
    )
    op.add_column(
        "quotations", sa.Column("selection_reason", sa.Text(), nullable=True)
    )

    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT id, form_data ->> 'expected_date' AS expected_date "
            "FROM purchase_requests"
        )
    ).mappings()
    for row in rows:
        raw = row["expected_date"]
        if not isinstance(raw, str) or len(raw) != 10:
            continue
        try:
            parsed = date.fromisoformat(raw)
        except ValueError:
            continue
        bind.execute(
            sa.text(
                "UPDATE purchase_requests SET needed_on = :needed_on WHERE id = :id"
            ),
            {"needed_on": parsed, "id": row["id"]},
        )

    categories = bind.execute(
        sa.text("SELECT id, form_schema FROM purchase_categories")
    ).mappings()
    for row in categories:
        schema = row["form_schema"]
        if not isinstance(schema, dict):
            continue
        changed = False
        properties = schema.get("properties")
        if isinstance(properties, dict) and "expected_date" in properties:
            properties = dict(properties)
            properties.pop("expected_date")
            schema = {**schema, "properties": properties}
            changed = True
        required = schema.get("required")
        if isinstance(required, list) and "expected_date" in required:
            schema = {
                **schema,
                "required": [name for name in required if name != "expected_date"],
            }
            changed = True
        if changed:
            bind.execute(
                sa.text(
                    "UPDATE purchase_categories "
                    "SET form_schema = CAST(:schema AS jsonb) WHERE id = :id"
                ),
                {"schema": json.dumps(schema, ensure_ascii=False), "id": row["id"]},
            )


def downgrade() -> None:
    bind = op.get_bind()
    categories = bind.execute(
        sa.text("SELECT id, form_schema ->> 'type' AS schema_type FROM purchase_categories")
    ).mappings()
    for row in categories:
        if row["schema_type"] != "object":
            continue
        bind.execute(
            sa.text(
                "UPDATE purchase_categories SET form_schema = jsonb_set("
                "form_schema, '{properties,expected_date}', "
                "CAST(:property AS jsonb), true"
                ") WHERE id = :id"
            ),
            {
                "property": json.dumps(
                    {
                        "type": "string",
                        "format": "date",
                        "title": "期望到货日期",
                    },
                    ensure_ascii=False,
                ),
                "id": row["id"],
            },
        )

    op.drop_column("quotations", "selection_reason")
    op.drop_column("purchase_order_lines", "unit")
    op.drop_column("purchase_orders", "promised_on")
    op.drop_column("purchase_items", "unit")
    op.drop_column("purchase_requests", "needed_on")
