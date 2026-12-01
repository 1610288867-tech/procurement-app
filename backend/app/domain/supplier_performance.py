"""供应商绩效的口径（纯函数，M19 / 阶段 6.1）。

============================ 交付指标口径 ============================
`purchase_orders.ordered_at` 与 `goods_receipts.received_at` 相减得到实际交付天数；
批次 A 已增加 `purchase_orders.promised_on`，因此可以单独计算准时率。
无承诺交期的订单不参与准时率，历史 NULL 不反推。

这里给出四个**能定义、能复核**的指标：
- 交付：单数、已收单数、平均与 P90 交付天数、**超 30 天仍未收货**的单数；
- 承诺交期：准时率、已交付样本数、超期未收货数；
- 验收：合格数量 ÷ 下单数量（同一家全部订单合并计算）；
- 价格：中标价相对**定标时同轮其他有效报价**均价的偏离度。

============================ 三条口径 ============================
1. **P90 用最近秩（nearest-rank）**，不插值 —— 样本只有几十条时，
   插值出来的"P90"会让读者以为有更多观测里的事实。
2. **分母为 0 一律返回 None，不返回 0.0**：没有可比对象和"完全一致"
   是两件事，报表上不能长得一样。
3. **资质到期只做"查询时判定"**：返回 OK / EXPIRING / EXPIRED / UNKNOWN，
   不落库、不引定时任务（与 M2 的既有做法同源）。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

# 资质到期提醒窗口：30 天内算"即将到期"
QUALIFICATION_WARN_DAYS = 30

# 超期未收货的告警线（天）
UNDELIVERED_ALERT_DAYS = 30

QUALIFICATION_OK = "OK"
QUALIFICATION_EXPIRING = "EXPIRING"
QUALIFICATION_EXPIRED = "EXPIRED"
QUALIFICATION_UNKNOWN = "UNKNOWN"

P90 = 90.0


@dataclass(frozen=True)
class DeliveryStats:
    """交付一组数。`avg_days` / `p90_days` 只按**已收货**的订单计算。"""

    order_count: int
    delivered_count: int
    avg_days: float | None
    p90_days: float | None
    undelivered_alert_count: int


@dataclass(frozen=True)
class PromisedDeliveryStats:
    """有承诺交期的准时交付统计。"""

    on_time_delivery_rate: float | None
    promised_delivered_count: int
    promised_overdue_open_count: int


def percentile(values: Sequence[float], p: float) -> float | None:
    """最近秩百分位。空样本或 p 越界 → None（不返回 0.0）。"""
    if not values:
        return None
    if not 0 < p <= 100:
        raise ValueError(f"百分位必须在 (0, 100] 之间：{p}")
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100 * len(ordered)))
    return float(ordered[rank - 1])


def delivery_days(ordered_at: datetime, received_at: datetime | None) -> float | None:
    """实际交付天数（天，保留两位）。未收货或时间倒挂 → None。

    时间倒挂不是"0 天"：数据库时钟与业务时钟不同步时它会出现，
    算成 0 会让"平均交付天数"被动变好看 —— 见 M17 的同一个教训。
    """
    if received_at is None:
        return None
    seconds = (received_at - ordered_at).total_seconds()
    if seconds < 0:
        return None
    return round(seconds / 86_400, 2)


def summarize_delivery(
    days: Sequence[float],
    *,
    order_count: int,
    undelivered_alert_count: int,
) -> DeliveryStats:
    """把交付天数汇总成一组数。`days` 只含已收货的订单。"""
    return DeliveryStats(
        order_count=order_count,
        delivered_count=len(days),
        avg_days=round(sum(days) / len(days), 2) if days else None,
        p90_days=percentile(days, P90),
        undelivered_alert_count=undelivered_alert_count,
    )


def summarize_promised_delivery(
    rows: Sequence[tuple[date | None, date | None]],
    *,
    today: date,
) -> PromisedDeliveryStats:
    """汇总 (承诺交期, 收货日期)；无承诺交期或未收货不进入准时率分母。"""
    delivered = [
        (promised, received)
        for promised, received in rows
        if promised is not None and received is not None
    ]
    on_time = sum(received <= promised for promised, received in delivered)
    overdue_open = sum(
        promised is not None and received is None and promised < today
        for promised, received in rows
    )
    return PromisedDeliveryStats(
        on_time_delivery_rate=(
            round(on_time / len(delivered), 4) if delivered else None
        ),
        promised_delivered_count=len(delivered),
        promised_overdue_open_count=overdue_open,
    )


def acceptance_rate(accepted: int, ordered: int) -> float | None:
    """验收合格率。分母为 0 → None；同时兜住"验收数量超过下单数量"的脏数据。"""
    if ordered <= 0:
        return None
    return round(min(accepted, ordered) / ordered, 4)


def price_deviation(order_amount_fen: int, peer_amounts_fen: Sequence[int]) -> float | None:
    """中标价相对同轮询价其他供应商均价的偏离度。

    正数表示比同行贵，负数表示便宜。没有可比报价（只有自己一家报）→ None。
    """
    peers = [amount for amount in peer_amounts_fen if amount > 0]
    if not peers:
        return None
    mean = sum(peers) / len(peers)
    return round((order_amount_fen - mean) / mean, 4)


def qualification_state(
    expires_at: datetime | None,
    *,
    now: datetime,
    warn_days: int = QUALIFICATION_WARN_DAYS,
) -> str:
    """资质状态：无有效期 → UNKNOWN；已过期 → EXPIRED；N 天内 → EXPIRING。"""
    if expires_at is None:
        return QUALIFICATION_UNKNOWN
    if expires_at <= now:
        return QUALIFICATION_EXPIRED
    if (expires_at - now).days < warn_days:
        return QUALIFICATION_EXPIRING
    return QUALIFICATION_OK


def days_until(expires_at: datetime | None, *, now: datetime) -> int | None:
    """距到期还有几天（已过期为负数）。没有有效期 → None。"""
    if expires_at is None:
        return None
    return (expires_at - now).days


__all__ = [
    "DeliveryStats",
    "P90",
    "PromisedDeliveryStats",
    "QUALIFICATION_EXPIRED",
    "QUALIFICATION_EXPIRING",
    "QUALIFICATION_OK",
    "QUALIFICATION_UNKNOWN",
    "QUALIFICATION_WARN_DAYS",
    "UNDELIVERED_ALERT_DAYS",
    "acceptance_rate",
    "days_until",
    "delivery_days",
    "percentile",
    "price_deviation",
    "qualification_state",
    "summarize_delivery",
    "summarize_promised_delivery",
]
