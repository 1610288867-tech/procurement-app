"""全链路跟踪的只读协调者（2026-12-02 阶段二.4）。

只读不写：读模型在 infrastructure/tracking_repo.py，派生在 domain/tracking.py；
权限与采购列表同一套语义（resolve_request_scope + 部门树），范围外一律 404。
"""
from __future__ import annotations

import uuid
from typing import Any

from app.domain.org import descendant_ids, parent_map
from app.domain.permissions import resolve_request_scope
from app.domain.tracking import derive_tracking_stages, match_summary
from app.errors import NotFoundError
from app.infrastructure.repositories.catalog_repo import CatalogRepository
from app.infrastructure.repositories.tracking_repo import TrackingRepository


class TrackingCoordinator:
    def __init__(self, session, catalog: CatalogRepository) -> None:
        self._session = session
        self._catalog = catalog

    async def _scope(self, roles: list[str], actor_id: uuid.UUID, department_id: uuid.UUID | None):
        if resolve_request_scope(roles, actor_id=actor_id, department_id=department_id).sees_all or department_id is None:
            return resolve_request_scope(roles, actor_id=actor_id, department_id=department_id)
        departments = await self._catalog.list_departments(only_active=False)
        parents = parent_map((row.id, row.parent_id) for row in departments)
        return resolve_request_scope(
            roles,
            actor_id=actor_id,
            department_id=department_id,
            sub_department_ids=descendant_ids(department_id, parents),
        )

    async def tracking(self, request_id: uuid.UUID, *, actor_id: uuid.UUID, roles: list[str], department_id: uuid.UUID | None) -> dict[str, Any]:
        repo = TrackingRepository(self._session)
        row = await repo.request_row(request_id)
        if row is None:
            raise NotFoundError('采购申请不存在')
        scope = await self._scope(roles, actor_id=actor_id, department_id=department_id)
        visible = scope.sees_all or (scope.only_self and row['requester_id'] == actor_id) or (
            bool(scope.department_ids) and row['department_id'] in scope.department_ids
        )
        if not visible:
            raise NotFoundError('采购申请不存在，或不在你的可见范围内')

        flow = await repo.flow(request_id)
        tasks = await repo.tasks(flow['id']) if flow else []
        quotations = await repo.quotation_rows(request_id)
        order = await repo.order(request_id)
        receipt = await repo.receipt(request_id)
        invoices = await repo.invoices(request_id)
        payments = await repo.payments(request_id)
        refunds = await repo.refunds(request_id)
        transactions = await repo.budget_transactions(request_id)

        voided = any(i.get('status') == 'VOIDED' for i in invoices)
        stages = derive_tracking_stages(
            request_status=row['status'],
            flow_status=(flow or {}).get('status'),
            steps=[],
            tasks=tasks,
            quotation_count=len(quotations),
            order_status=(order or {}).get('status'),
            receipt_status=(receipt or {}).get('status'),
            invoice_statuses=[str(i.get('status') or '') for i in invoices],
            voided_invoice=voided,
            payment_statuses=[str(p.get('status') or '') for p in payments],
            refund_count=len(refunds),
        )
        invoice_sum = sum(int(i.get('amount') or 0) for i in invoices)
        paid_sum = sum(int(p.get('amount') or 0) for p in payments if p.get('status') == 'PAID')
        order_amount = (order or {}).get('amount')

        def safe(v: Any) -> Any:
            return str(v) if isinstance(v, uuid.UUID) else v

        return {
            'request': {k: safe(v) for k, v in row.items()},
            'stages': [
                {'key': s.key, 'title': s.title, 'state': s.state, 'detail': s.detail} for s in stages
            ],
            'approval': {
                'flow_status': (flow or {}).get('status'),
                'current_step_order': (flow or {}).get('current_step_order'),
                'tasks': tasks,
            },
            'quotations': quotations,
            'order': order,
            'receipt': receipt,
            'invoices': invoices,
            'payments': payments,
            'refunds': refunds,
            'budget_transactions': transactions,
            'match': match_summary(
                order_amount_fen=order_amount,
                invoice_amount_fen=invoice_sum,
                paid_amount_fen=paid_sum,
            ),
        }
