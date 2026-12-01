"""供应商绩效的用例层（M19 / 阶段 6.1）。

三件事：查得到（404 语义）、算得对（口径在领域层）、
看得清来源（每条订单都带"多少天到的"，报表才有下钻的可能）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from typing import TYPE_CHECKING

from app.domain.supplier_performance import (
    UNDELIVERED_ALERT_DAYS,
    DeliveryStats,
    PromisedDeliveryStats,
    acceptance_rate,
    days_until,
    delivery_days,
    price_deviation,
    qualification_state,
    summarize_delivery,
    summarize_promised_delivery,
)
from app.errors import NotFoundError

#: 单组织固定东八区。中国无夏令时，不引入 tzdata 依赖。
BUSINESS_TZ = timezone(timedelta(hours=8))

if TYPE_CHECKING:  # pragma: no cover - 只为类型检查
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.application.ports import CatalogRepositoryPort, UnitOfWork
    from app.infrastructure.repositories.supplier_performance_repo import (
        SupplierPerformanceRepository,
    )


@dataclass(frozen=True)
class PerformanceOrder:
    order_no: str
    request_id: uuid.UUID
    amount_fen: int
    ordered_at: datetime
    promised_on: date | None
    received_at: datetime | None
    delivery_days: float | None


@dataclass(frozen=True)
class SupplierPerformance:
    supplier_id: uuid.UUID
    supplier_name: str
    supplier_code: str
    active: bool
    delivery: DeliveryStats
    promised_delivery: PromisedDeliveryStats
    acceptance_rate: float | None
    accepted_quantity: int
    ordered_quantity: int
    price_deviation: float | None
    peer_quote_count: int
    qualification_expires_at: datetime | None
    qualification_state: str
    days_until_expiry: int | None
    orders: tuple[PerformanceOrder, ...]


class SupplierPerformanceCoordinator:
    def __init__(
        self,
        *,
        catalog: CatalogRepositoryPort,
        performance: SupplierPerformanceRepository,
        uow: UnitOfWork,
        now: datetime | None = None,
    ) -> None:
        self._catalog = catalog
        self._performance = performance
        self._uow = uow
        self._now = now

    @property
    def now(self) -> datetime:
        # 时钟只在这里取一次：同一次查询里"还有几天到期"不能一会儿 7 一会儿 6
        return self._now or datetime.now(UTC)

    async def get(self, supplier_id: uuid.UUID) -> SupplierPerformance:
        supplier = await self._catalog.get_supplier(supplier_id)
        if supplier is None:
            raise NotFoundError(f"供应商不存在：{supplier_id}")

        now = self.now
        today = now.astimezone(BUSINESS_TZ).date()
        rows = await self._performance.orders_of(supplier_id)
        days: list[float] = []
        promised_rows: list[tuple[date | None, date | None]] = []
        overdue = 0
        orders: list[PerformanceOrder] = []
        for row in rows:
            span = delivery_days(row["ordered_at"], row["received_at"])
            if span is not None:
                days.append(span)
            elif (now - row["ordered_at"]).days > UNDELIVERED_ALERT_DAYS:
                # 未收货且下单已超 30 天 —— 这才是需要人去看的那一批
                overdue += 1
            received_on = (
                row["received_at"].astimezone(BUSINESS_TZ).date()
                if row["received_at"] is not None
                else None
            )
            promised_rows.append((row["promised_on"], received_on))
            orders.append(
                PerformanceOrder(
                    order_no=row["order_no"],
                    request_id=row["request_id"],
                    amount_fen=row["amount_fen"],
                    ordered_at=row["ordered_at"],
                    promised_on=row["promised_on"],
                    received_at=row["received_at"],
                    delivery_days=span,
                )
            )

        accepted, ordered = await self._performance.quantities(supplier_id)
        deviation = await self._deviation(supplier_id)

        return SupplierPerformance(
            supplier_id=supplier_id,
            supplier_name=supplier.name,
            supplier_code=supplier.code,
            active=supplier.active,
            delivery=summarize_delivery(
                days, order_count=len(orders), undelivered_alert_count=overdue
            ),
            promised_delivery=summarize_promised_delivery(
                promised_rows, today=today
            ),
            acceptance_rate=acceptance_rate(accepted, ordered),
            accepted_quantity=accepted,
            ordered_quantity=ordered,
            price_deviation=deviation[0],
            peer_quote_count=deviation[1],
            qualification_expires_at=supplier.qualification_expires_at,
            qualification_state=qualification_state(
                supplier.qualification_expires_at, now=now
            ),
            days_until_expiry=days_until(supplier.qualification_expires_at, now=now),
            orders=tuple(orders),
        )

    async def _deviation(self, supplier_id: uuid.UUID) -> tuple[float | None, int]:
        """按订单算偏离度再取平均 —— 不是"把金额加起来除一遍"。

        后者会被一张大单绑架：一次 100 万的采购能把 20 次小额采购的
        议价表现全盖过去，看起来"这家很便宜"，其实只是那一单大。
        """
        peers: dict[uuid.UUID, list[int]] = {}
        for row in await self._performance.peer_quotes(supplier_id):
            peers.setdefault(row["request_id"], []).append(row["amount_fen"])

        per_order: list[float] = []
        for row in await self._performance.orders_of(supplier_id):
            amounts = peers.get(row["request_id"])
            if not amounts:
                continue
            deal_unit_price = row["deal_unit_price_fen"] or row["amount_fen"]
            value = price_deviation(deal_unit_price, amounts)
            if value is not None:
                per_order.append(value)

        if not per_order:
            return None, 0
        return round(sum(per_order) / len(per_order), 4), sum(
            len(amounts) for amounts in peers.values()
        )


def supplier_performance_coordinator(session: AsyncSession) -> SupplierPerformanceCoordinator:
    from app.infrastructure.repositories.catalog_repo import CatalogRepository
    from app.infrastructure.repositories.supplier_performance_repo import (
        SupplierPerformanceRepository,
    )

    return SupplierPerformanceCoordinator(
        catalog=CatalogRepository(session),
        performance=SupplierPerformanceRepository(session),
        uow=session,
    )


__all__ = [
    "PerformanceOrder",
    "SupplierPerformance",
    "SupplierPerformanceCoordinator",
    "supplier_performance_coordinator",
]
