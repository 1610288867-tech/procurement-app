"""供应商绩效的取数（M19 / 阶段 6.1）。

**只取数，不算账**：口径全部在 `app/domain/supplier_performance.py` 里，
这里只负责把四组原始事实捞出来 —— 交付时间、验收数量、下单数量、同行报价。
算账放领域层的好处是可以拿纯函数测边界（时间倒挂、分母为 0、只有一家报价），
不必每次都造库。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.records.fulfillment import (
    GoodsReceiptLineRecord,
    GoodsReceiptRecord,
    PurchaseOrderLineRecord,
    PurchaseOrderRecord,
)
from app.infrastructure.records.purchase import RequestEventRecord
from app.infrastructure.records.sourcing import QuotationRecord


class SupplierPerformanceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def orders_of(self, supplier_id: uuid.UUID) -> Sequence[dict[str, Any]]:
        """这家供应商的全部订单，连同收货时间（未收货的 `received_at` 为 None）。"""
        stmt = (
            select(
                PurchaseOrderRecord.id,
                PurchaseOrderRecord.request_id,
                PurchaseOrderRecord.order_no,
                PurchaseOrderRecord.amount,
                PurchaseOrderRecord.ordered_at,
                PurchaseOrderRecord.promised_on,
                GoodsReceiptRecord.received_at,
                QuotationRecord.amount,
            )
            .outerjoin(
                GoodsReceiptRecord, GoodsReceiptRecord.order_id == PurchaseOrderRecord.id
            )
            .outerjoin(
                QuotationRecord,
                and_(
                    QuotationRecord.request_id == PurchaseOrderRecord.request_id,
                    QuotationRecord.supplier_id == PurchaseOrderRecord.supplier_id,
                    QuotationRecord.status == "SELECTED",
                ),
            )
            .where(PurchaseOrderRecord.supplier_id == supplier_id)
            .order_by(PurchaseOrderRecord.ordered_at.desc())
        )
        rows = (await self._session.execute(stmt)).all()
        return [
            {
                "order_id": row[0],
                "request_id": row[1],
                "order_no": row[2],
                "amount_fen": row[3],
                "ordered_at": row[4],
                "promised_on": row[5],
                "received_at": row[6],
                "deal_unit_price_fen": row[7],
            }
            for row in rows
        ]

    async def quantities(self, supplier_id: uuid.UUID) -> tuple[int, int]:
        """(验收合格数量合计, 已收货订单的下单数量合计)。

        分子分母取**同一个集合**（已收货的订单）—— 否则一张还没到货的单子
        就会把合格率整体拉低，而那反映的是"还没到货"，不是"货不合格"。
        旧实现分母按全部订单取（含未收货），与本注释承诺的口径正好相反；
        未收货订单的交付情况由 `orders_of` 的超期未收货计数单独呈现。
        """
        ordered_stmt = (
            select(func.coalesce(func.sum(PurchaseOrderLineRecord.quantity), 0))
            .join(
                PurchaseOrderRecord,
                PurchaseOrderRecord.id == PurchaseOrderLineRecord.order_id,
            )
            # 分母只算已收货订单：与分子（验收数量必然来自收货单）同一集合
            .join(
                GoodsReceiptRecord,
                GoodsReceiptRecord.order_id == PurchaseOrderRecord.id,
            )
            .where(PurchaseOrderRecord.supplier_id == supplier_id)
        )
        accepted_stmt = (
            select(func.coalesce(func.sum(GoodsReceiptLineRecord.accepted_quantity), 0))
            .join(
                GoodsReceiptRecord,
                GoodsReceiptRecord.id == GoodsReceiptLineRecord.receipt_id,
            )
            .join(
                PurchaseOrderRecord,
                PurchaseOrderRecord.id == GoodsReceiptRecord.order_id,
            )
            .where(PurchaseOrderRecord.supplier_id == supplier_id)
        )
        ordered = int((await self._session.execute(ordered_stmt)).scalar() or 0)
        accepted = int((await self._session.execute(accepted_stmt)).scalar() or 0)
        return accepted, ordered

    async def peer_quotes(
        self, supplier_id: uuid.UUID
    ) -> Sequence[dict[str, Any]]:
        """这家中过标的那些申请里，**其他供应商**的报价。

        只比"同一轮询价"，不跨申请比 —— 不同申请的需求不同，
        跨轮比出来的偏离度没有业务含义。
        """
        winners = select(PurchaseOrderRecord.request_id).where(
            PurchaseOrderRecord.supplier_id == supplier_id
        )
        stmt = select(
            RequestEventRecord.request_id, RequestEventRecord.payload
        ).where(
            RequestEventRecord.request_id.in_(winners),
            RequestEventRecord.event_type == "QUOTATION_AWARDED",
        )
        quotes: list[dict[str, Any]] = []
        for request_id, payload in (await self._session.execute(stmt)).all():
            effective = payload.get("effective_quotes", [])
            if not isinstance(effective, list):
                continue
            for quote in effective:
                if not isinstance(quote, dict):
                    continue
                if str(quote.get("supplier_id")) == str(supplier_id):
                    continue
                amount = quote.get("amount_fen")
                if isinstance(amount, int) and amount > 0:
                    quotes.append(
                        {"request_id": request_id, "amount_fen": amount}
                    )
        return quotes


__all__ = ["SupplierPerformanceRepository"]
