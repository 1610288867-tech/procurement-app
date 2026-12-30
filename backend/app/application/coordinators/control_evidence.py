"""内控证据包：把一张申请的既有事实聚合成 Record + Releases。

这是**只读聚合**：不新增事实，不写事件，也不扩大权限。
每个分区先通过既有用例的可见范围，再做角色级可见性控制。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from app.application.coordinators.settlement import invoice_payload, payment_payload
from app.domain.budget_evidence import check_budget_evidence
from app.domain.events import requester_visible_event
from app.domain.permissions import (
    ROLE_ADMIN,
    ROLE_FINANCE,
    ROLE_PROCUREMENT,
    ROLE_RECEIVER,
    sees_commercial_details,
)
from app.domain.sourcing_policy import count_counted_quotations
from app.infrastructure.repositories.fulfillment_repo import FulfillmentRepository
from app.infrastructure.repositories.quotation_repo import QuotationRepository

if TYPE_CHECKING:
    from app.application.coordinators.approval import ApprovalCoordinator
    from app.application.coordinators.purchase import PurchaseCoordinator
    from app.application.coordinators.settlement import SettlementCoordinator
    from app.application.ports import BudgetLedgerPort


SCHEMA_VERSION = "1.1"


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    return value.isoformat()


def _section(status: str, data: Any = None) -> dict[str, Any]:
    return {"status": status, "data": data}


def _request_payload(record: Any, items: Sequence[Any]) -> dict[str, Any]:
    return {
        "id": str(record.id),
        "code": record.code,
        "requester_id": str(record.requester_id),
        "department_id": str(record.department_id),
        "category_id": str(record.category_id),
        "title": record.title,
        "reason": record.reason,
        "amount_total_fen": int(record.amount_total),
        "urgency": record.urgency,
        "needed_on": _iso(record.needed_on),
        "status": record.status,
        "version": int(record.version),
        "budget_id": str(record.budget_id) if record.budget_id else None,
        "created_at": _iso(record.created_at),
        "updated_at": _iso(record.updated_at),
        "submitted_at": _iso(record.submitted_at),
        "closed_at": _iso(record.closed_at),
        "items": [
            {
                "id": str(item.id),
                "line_no": int(item.line_no),
                "name": item.name,
                "spec": item.spec,
                "quantity": int(item.quantity),
                "unit": item.unit,
                "unit_price_fen": int(item.unit_price),
                "amount_fen": int(item.amount),
            }
            for item in items
        ],
    }


def _flow_payload(flow: Any, tasks: Sequence[Any]) -> dict[str, Any]:
    return {
        "id": str(flow.id),
        "request_id": str(flow.request_id),
        "status": flow.status,
        "current_step_order": int(flow.current_step_order),
        "policy_version": int(flow.policy_version),
        "policy_snapshot": flow.policy_snapshot,
        "started_at": _iso(flow.started_at),
        "completed_at": _iso(flow.completed_at),
        "tasks": [
            {
                "id": str(task.id),
                "step_order": int(task.step_order),
                "role": task.role,
                "mode": task.mode,
                "status": task.status,
                "assignee_id": str(task.assignee_id) if task.assignee_id else None,
                "decided_by": str(task.decided_by) if task.decided_by else None,
                "decided_at": _iso(task.decided_at),
                "comment": task.comment,
                "version": int(task.version),
                "clause_key": task.clause_key,
            }
            for task in tasks
        ],
    }


def _attachment_payload(record: Any) -> dict[str, Any]:
    return {
        "id": str(record.id),
        "request_id": str(record.request_id),
        "kind": record.kind,
        "original_filename": record.original_filename,
        "content_type": record.content_type,
        "size_bytes": int(record.size_bytes),
        "sha256": record.sha256,
        "uploaded_by": str(record.uploaded_by),
        "created_at": _iso(record.created_at),
    }


def _transaction_payload(record: Any) -> dict[str, Any]:
    return {
        "id": str(record.id),
        "budget_id": str(record.budget_id),
        "request_id": str(record.request_id),
        "seq": int(record.seq),
        "kind": record.kind,
        "amount_fen": int(record.amount),
        "created_at": _iso(record.created_at),
    }


class ControlEvidenceCoordinator:
    def __init__(
        self,
        *,
        purchase: PurchaseCoordinator,
        approval: ApprovalCoordinator,
        settlement: SettlementCoordinator,
        budgets: BudgetLedgerPort,
        quotations: QuotationRepository,
        fulfillment: FulfillmentRepository,
    ) -> None:
        self._purchase = purchase
        self._approval = approval
        self._settlement = settlement
        self._budgets = budgets
        self._quotations = quotations
        self._fulfillment = fulfillment

    async def evidence(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
    ) -> dict[str, Any]:
        record, items, releases = await self._purchase.get_request_detail(
            request_id=request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )

        attachments = await self._purchase.list_attachments(
            request_id=request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )

        if not {ROLE_PROCUREMENT, ROLE_FINANCE}.intersection(roles):
            sourcing_section = _section("NOT_PERMITTED")
        else:
            quotation_rows = await self._quotations.list_for_request(request_id)
            if not quotation_rows:
                sourcing_section = _section("NOT_PRESENT")
            else:
                selected = next(
                    (row for row in quotation_rows if row.status == "SELECTED"), None
                )
                award_event = next(
                    (row for row in releases if row.event_type == "QUOTATION_AWARDED"),
                    None,
                )
                effective_quotes = (
                    award_event.payload.get("effective_quotes", [])
                    if award_event is not None
                    and isinstance(award_event.payload, dict)
                    else []
                )
                effective_amounts = [
                    int(quote["amount_fen"])
                    for quote in effective_quotes
                    if isinstance(quote, dict)
                    and isinstance(quote.get("amount_fen"), int)
                ]
                sourcing_section = _section(
                    "OK",
                    {
                        # 家数不算 SUPERSEDED（更正报价后的历史行）——2B.4 / #28
                        "quotation_count": count_counted_quotations(
                            row.status for row in quotation_rows
                        ),
                        "effective_quote_count": len(effective_amounts),
                        "lowest_effective_unit_price_fen": (
                            min(effective_amounts) if effective_amounts else None
                        ),
                        "quotations": [
                            {
                                "id": str(row.id),
                                "supplier_id": str(row.supplier_id),
                                "unit_price_fen": int(row.amount),
                                "status": row.status,
                                "selection_reason": row.selection_reason,
                                "valid_until": _iso(row.valid_until),
                            }
                            for row in quotation_rows
                        ],
                        "selected": (
                            {
                                "id": str(selected.id),
                                "supplier_id": str(selected.supplier_id),
                                "unit_price_fen": int(selected.amount),
                                "selection_reason": selected.selection_reason,
                            }
                            if selected is not None
                            else None
                        ),
                    },
                )

        if not {
            ROLE_PROCUREMENT,
            ROLE_FINANCE,
            ROLE_RECEIVER,
        }.intersection(roles):
            fulfillment_section = _section("NOT_PERMITTED")
        else:
            order = await self._fulfillment.order_of(request_id)
            if order is None:
                fulfillment_section = _section("NOT_PRESENT")
            else:
                order_lines = await self._fulfillment.order_lines(order.id)
                receipt = await self._fulfillment.receipt_of(request_id)
                receipt_lines = (
                    await self._fulfillment.receipt_lines(receipt.id)
                    if receipt is not None
                    else []
                )
                fulfillment_section = _section(
                    "OK",
                    {
                        "order": {
                            "id": str(order.id),
                            "order_no": order.order_no,
                            "supplier_id": str(order.supplier_id),
                            "amount_fen": int(order.amount),
                            "status": order.status,
                            "ordered_at": _iso(order.ordered_at),
                            "promised_on": _iso(order.promised_on),
                        },
                        "lines": [
                            {
                                "id": str(line.id),
                                "line_no": int(line.line_no),
                                "name": line.name,
                                "spec": line.spec,
                                "quantity": int(line.quantity),
                                "unit": line.unit,
                                "unit_price_fen": int(line.unit_price),
                                "amount_fen": int(line.amount),
                            }
                            for line in order_lines
                        ],
                        "receipt": (
                            {
                                "id": str(receipt.id),
                                "receiver_id": str(receipt.receiver_id),
                                "status": receipt.status,
                                "note": receipt.note,
                                "received_at": _iso(receipt.received_at),
                                "lines": [
                                    {
                                        "order_line_id": str(line.order_line_id),
                                        "accepted_quantity": int(line.accepted_quantity),
                                    }
                                    for line in receipt_lines
                                ],
                            }
                            if receipt is not None
                            else None
                        ),
                    },
                )

        if record.status == "DRAFT":
            approval_section = _section("NOT_PRESENT")
        else:
            flow, tasks = await self._approval.list_flow(request_id=request_id)
            approval_section = _section("OK", _flow_payload(flow, tasks))

        invoices = await self._settlement.list_invoices(
            request_id=request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )
        payments = await self._settlement.list_payments(
            request_id=request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )
        refunds = await self._settlement.list_refunds(
            request_id=request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )

        can_see_match = {ROLE_PROCUREMENT, ROLE_FINANCE}.intersection(roles)
        if can_see_match:
            match = await self._settlement.match_precheck(
                request_id=request_id,
                actor_id=actor_id,
                roles=roles,
                department_id=department_id,
            )
            match_section = _section("OK", match)
        else:
            match_section = _section("NOT_PERMITTED")

        can_see_budget = {ROLE_FINANCE, ROLE_ADMIN}.intersection(roles)
        if not can_see_budget:
            budget_section = _section("NOT_PERMITTED")
        else:
            transactions = [
                _transaction_payload(row)
                for row in await self._budgets.list_transactions_for_request(request_id)
            ]
            if record.budget_id is None and not transactions:
                budget_section = _section("NOT_PRESENT")
            else:
                detached = record.budget_id is None
                snapshot = (
                    None
                    if detached
                    else await self._budgets.snapshot(record.budget_id)
                )
                payment_facts = [
                    {
                        "status": row.status,
                        "amount_fen": int(row.amount),
                        "refunded_fen": int(row.refunded_fen),
                    }
                    for row in payments
                ]
                refund_facts = [
                    {"amount_fen": int(row["amount_fen"])} for row in refunds
                ]
                totals, checks = check_budget_evidence(
                    request_status=record.status,
                    transactions=transactions,
                    payments=payment_facts,
                    refunds=refund_facts,
                    detached=detached,
                )
                budget_section = _section(
                    "DETACHED" if detached else "OK",
                    {
                        "budget_id": str(record.budget_id) if record.budget_id else None,
                        "snapshot": None
                        if snapshot is None
                        else {
                            "total_fen": int(snapshot[0]),
                            "reserved_fen": int(snapshot[1]),
                            "spent_fen": int(snapshot[2]),
                        },
                        "transactions": transactions,
                        "totals": totals.__dict__,
                        "checks": [check.as_dict() for check in checks],
                        "message": (
                            "历史单据当前未关联预算行；仅展示可核对的历史流水与资金事实。"
                            if detached
                            else None
                        ),
                    },
                )

        # ============================ releases 收口（口径①，2026-12-21 拍板） ============================
        # releases 是事件原始 payload 的逐条回放 —— 各家报价、定标理由都在里面。
        # 非商业角色走与时间线**同一个**收口函数（events.requester_visible_event）：
        # 各家报价整条剔除、定标事件裁掉理由与各家报价，保留成交供应商与成交价。
        commercial_viewer = sees_commercial_details(roles)
        # 口径①（2026-12-22）：报价附件的 ATTACHMENT_* 事件对非商业角色
        # 整条剔除 —— 判据数据只查一次，与时间线同一收口函数。
        requester_quotation_ids = (
            ()
            if commercial_viewer
            else await self._purchase.quotation_attachment_ids(request_id)
        )

        def _release_row(row: Any) -> dict[str, Any]:
            if commercial_viewer:
                payload: Any = row.payload
            else:
                keep, trimmed = requester_visible_event(
                    row.event_type,
                    dict(row.payload or {}),
                    quotation_attachment_ids=requester_quotation_ids,
                )
                payload = trimmed if keep else row.payload
            return {
                "id": str(row.id),
                "request_id": str(row.request_id),
                "event_type": row.event_type,
                "from_status": row.from_status,
                "to_status": row.to_status,
                "actor_id": str(row.actor_id),
                "payload": payload,
                "created_at": _iso(row.created_at),
            }

        visible_releases = [
            _release_row(row)
            for row in releases
            if commercial_viewer
            or requester_visible_event(
                row.event_type,
                dict(row.payload or {}),
                quotation_attachment_ids=requester_quotation_ids,
            )[0]
        ]

        return {
            "schema_version": SCHEMA_VERSION,
            "generated_at": datetime.now(UTC),
            "record": {
                "request": _section("OK", _request_payload(record, items)),
                "sourcing": sourcing_section,
                "fulfillment": fulfillment_section,
                "approval": approval_section,
                "attachments": _section(
                    "OK",
                    [_attachment_payload(row) for row in attachments],
                ),
                "invoices": _section(
                    "OK",
                    [invoice_payload(row) for row in invoices],
                ),
                "payments": _section(
                    "OK",
                    [payment_payload(row) for row in payments],
                ),
                "refunds": _section("OK", refunds),
                "match": match_section,
                "budget": budget_section,
            },
            "releases": visible_releases,
        }


