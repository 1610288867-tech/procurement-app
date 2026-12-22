"""全链路跟踪的只读读模型（2026-12-02 阶段二.4）。

只做 SELECT，不写任何表；每张表按 request_id 取数并转成 dict，
派生逻辑在 `domain/tracking.py`，编排在其上的协调者里。
"""
from __future__ import annotations

import uuid

from sqlalchemy import text


class TrackingRepository:
    def __init__(self, session) -> None:
        self._session = session

    async def _rows(self, sql: str, params: dict | None = None) -> list[dict]:
        result = await self._session.execute(text(sql), params or {})
        return [dict(row._mapping) for row in result]

    async def request_row(self, request_id: uuid.UUID) -> dict | None:
        rows = await self._rows(
            'select id, code, title, status, urgency, amount_total, department_id, category_id, requester_id, created_at, updated_at from purchase_requests where id = :rid',
            {'rid': request_id},
        )
        return rows[0] if rows else None

    async def flow(self, request_id: uuid.UUID) -> dict | None:
        rows = await self._rows(
            'select id, status, current_step_order, policy_snapshot from approval_flows where request_id = :rid order by started_at desc limit 1',
            {'rid': request_id},
        )
        return rows[0] if rows else None

    async def tasks(self, flow_id: uuid.UUID) -> list[dict]:
        return await self._rows(
            'select step_order, role, status, assignee_id, decided_at, created_at from approval_tasks where flow_id = :fid order by step_order',
            {'fid': flow_id},
        )

    async def quotation_rows(self, request_id: uuid.UUID) -> list[dict]:
        return await self._rows(
            'select supplier_id, amount, status, created_at from quotations where request_id = :rid order by created_at',
            {'rid': request_id},
        )

    async def order(self, request_id: uuid.UUID) -> dict | None:
        rows = await self._rows(
            'select id, status, amount, ordered_at from purchase_orders where request_id = :rid',
            {'rid': request_id},
        )
        return rows[0] if rows else None

    async def receipt(self, request_id: uuid.UUID) -> dict | None:
        rows = await self._rows(
            'select id, status, received_at from goods_receipts where request_id = :rid',
            {'rid': request_id},
        )
        return rows[0] if rows else None

    async def invoices(self, request_id: uuid.UUID) -> list[dict]:
        return await self._rows(
            'select invoice_no, status, amount, tax_amount from invoices where request_id = :rid order by created_at',
            {'rid': request_id},
        )

    async def payments(self, request_id: uuid.UUID) -> list[dict]:
        # refunded_fen 参与净额口径（已付净额 = 成功付款毛额 − 已退），见 domain/tracking.amount_summary
        return await self._rows(
            'select attempt_no, status, amount, refunded_fen from payments where request_id = :rid order by attempt_no',
            {'rid': request_id},
        )

    async def refunds(self, request_id: uuid.UUID) -> list[dict]:
        return await self._rows(
            'select r.payment_id, r.amount, r.reason from payment_refunds r join payments p on p.id = r.payment_id where p.request_id = :rid',
            {'rid': request_id},
        )

    async def budget_transactions(self, request_id: uuid.UUID) -> list[dict]:
        return await self._rows(
            'select kind, amount, created_at from budget_transactions where request_id = :rid order by created_at',
            {'rid': request_id},
        )
