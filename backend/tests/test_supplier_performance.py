"""供应商绩效的口径测试（纯函数，M19 / 阶段 6.1）。"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from app.domain import supplier_performance
from app.domain.supplier_performance import (
    QUALIFICATION_EXPIRED,
    QUALIFICATION_EXPIRING,
    QUALIFICATION_OK,
    QUALIFICATION_UNKNOWN,
    acceptance_rate,
    days_until,
    delivery_days,
    percentile,
    price_deviation,
    qualification_state,
    summarize_delivery,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 10, 31, 12, 0, tzinfo=UTC)


class TestPercentile:
    def test_nearest_rank_picks_the_observed_value(self) -> None:
        # 10 个样本的 P90 是第 9 个（最近秩），不是"最大两个的平均"
        values = [float(n) for n in range(1, 11)]
        assert percentile(values, 90.0) == 9.0

    def test_single_sample_is_its_own_p90(self) -> None:
        assert percentile([4.5], 90.0) == 4.5

    def test_empty_sample_is_none_not_zero(self) -> None:
        assert percentile([], 90.0) is None

    def test_out_of_range_percentile_is_rejected(self) -> None:
        with pytest.raises(ValueError):
            percentile([1.0], 0.0)


class TestDeliveryDays:
    def test_counts_whole_and_fractional_days(self) -> None:
        assert delivery_days(NOW, NOW + timedelta(days=3, hours=12)) == 3.5

    def test_unreceived_order_has_no_days(self) -> None:
        assert delivery_days(NOW, None) is None

    def test_clock_going_backwards_is_not_zero_days(self) -> None:
        # 算成 0 会让"平均交付天数"被动变好看，所以宁可给 None
        assert delivery_days(NOW, NOW - timedelta(hours=1)) is None


class TestSummarize:
    def test_averages_only_received_orders(self) -> None:
        stats = summarize_delivery([2.0, 4.0, 9.0], order_count=5, undelivered_alert_count=2)
        assert stats.order_count == 5
        assert stats.delivered_count == 3
        assert stats.avg_days == 5.0
        assert stats.p90_days == 9.0
        assert stats.undelivered_alert_count == 2

    def test_no_delivery_yet_gives_none_not_zero(self) -> None:
        stats = summarize_delivery([], order_count=2, undelivered_alert_count=2)
        assert stats.avg_days is None
        assert stats.p90_days is None


class TestPromisedDelivery:
    def test_rates_only_orders_with_a_promise_and_receipt(self) -> None:
        stats = supplier_performance.summarize_promised_delivery(
            [
                (date(2026, 12, 10), date(2026, 12, 9)),
                (date(2026, 12, 10), date(2026, 12, 11)),
                (None, date(2026, 12, 9)),
                (date(2026, 12, 10), None),
                (date(2027, 1, 1), None),
            ],
            today=date(2026, 12, 20),
        )

        assert stats.on_time_delivery_rate == 0.5
        assert stats.promised_delivered_count == 2
        assert stats.promised_overdue_open_count == 1

    def test_no_promised_delivery_sample_has_no_rate(self) -> None:
        stats = supplier_performance.summarize_promised_delivery(
            [(None, date(2026, 12, 11))], today=date(2026, 12, 20)
        )
        assert stats.on_time_delivery_rate is None
        assert stats.promised_delivered_count == 0


class TestAcceptanceRate:
    def test_ratio_is_kept_to_four_decimals(self) -> None:
        assert acceptance_rate(90, 100) == 0.9

    def test_nothing_ordered_is_none(self) -> None:
        assert acceptance_rate(0, 0) is None

    def test_over_acceptance_is_capped_at_one(self) -> None:
        # 脏数据不能让合格率超过 100%
        assert acceptance_rate(120, 100) == 1.0


class TestPriceDeviation:
    def test_expensive_against_peers_is_positive(self) -> None:
        assert price_deviation(1200, [1000, 1000]) == 0.2

    def test_cheaper_than_peers_is_negative(self) -> None:
        assert price_deviation(800, [1000, 1000]) == -0.2

    def test_no_peer_quote_is_none(self) -> None:
        assert price_deviation(1000, []) is None
        assert price_deviation(1000, [0]) is None


class TestQualification:
    def test_no_expiry_date_is_unknown(self) -> None:
        assert qualification_state(None, now=NOW) == QUALIFICATION_UNKNOWN

    def test_past_date_is_expired(self) -> None:
        assert qualification_state(NOW - timedelta(days=1), now=NOW) == QUALIFICATION_EXPIRED

    def test_within_warn_window_is_expiring(self) -> None:
        assert qualification_state(NOW + timedelta(days=7), now=NOW) == QUALIFICATION_EXPIRING

    def test_far_future_is_ok(self) -> None:
        assert qualification_state(NOW + timedelta(days=200), now=NOW) == QUALIFICATION_OK

    def test_days_until_counts_both_directions(self) -> None:
        assert days_until(NOW + timedelta(days=30), now=NOW) == 30
        assert days_until(NOW - timedelta(days=2), now=NOW) == -2
        assert days_until(None, now=NOW) is None
