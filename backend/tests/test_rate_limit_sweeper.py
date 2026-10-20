"""限流表的独立清理任务（M17.5 收尾）。

要钉住三件事：

1. **跨桶删**：过期事件不论属于哪个 bucket 都会被清掉 —— 写入时的 `sweep(bucket=…)`
   只清"还在被写的那一桶"，某个桶没人来了就再也清不到；
2. **只删过期的**：保留期内的行必须还在（否则清理任务会把正在生效的限流计数抹掉）；
3. **可停**：`start()` 起的后台任务能被 `stop()` 取消并 await 干净 ——
   停机顺序里它排在 `engine.dispose()` 之前（`main.py` 的 lifespan）。
"""

from __future__ import annotations

import logging
import time
import uuid

import pytest

from app.infrastructure.rate_limit_repo import RateLimitStore
from app.infrastructure.rate_limit_sweeper import (
    RETENTION_SECONDS,
    RateLimitSweeper,
    sweep_stale,
)

pytestmark = pytest.mark.integration


def _subject() -> str:
    return f"t-sweep-{uuid.uuid4().hex[:12]}"


async def test_sweep_removes_rows_older_than_retention_across_buckets() -> None:
    now = time.time()
    subject = _subject()
    store = RateLimitStore()
    await store.add_event(bucket="SWEEP_A", subject=subject, amount=1, at=now - RETENTION_SECONDS - 1)
    await store.add_event(bucket="SWEEP_B", subject=subject, amount=1, at=now - RETENTION_SECONDS - 1)
    await store.add_event(bucket="SWEEP_A", subject=subject, amount=1, at=now - 60)

    events, _leases = await sweep_stale(now=now, store=store)

    assert events >= 2
    assert await store.count_events(bucket="SWEEP_A", subject=subject, since=0.0) == 1
    assert await store.count_events(bucket="SWEEP_B", subject=subject, since=0.0) == 0


async def test_sweep_keeps_rows_inside_the_retention_window() -> None:
    """保留期内的行必须留着 —— 否则清理任务等于"定期清空限流"。

    注意：计数是"窗口内 sum"，删掉 7 天前的行不影响 5 分钟窗口的判定；
    这条测试守的是"别把保留期算成窗口"。
    """
    now = time.time()
    subject = _subject()
    store = RateLimitStore()
    recent = now - RETENTION_SECONDS + 60
    await store.add_event(bucket="SWEEP_KEEP", subject=subject, amount=3, at=recent)

    await sweep_stale(now=now, store=store)

    assert await store.count_events(bucket="SWEEP_KEEP", subject=subject, since=0.0) == 1
    assert await store.sum_events(bucket="SWEEP_KEEP", subject=subject, since=0.0) == 3


async def test_sweep_expires_leases_too() -> None:
    now = time.time()
    subject = _subject()
    store = RateLimitStore()
    await store.take_lease(
        bucket="SWEEP_LEASE", subject=subject, now=now - RETENTION_SECONDS - 1, gap_seconds=0.0
    )

    _events, leases = await sweep_stale(now=now, store=store)

    assert leases >= 1
    assert await store.last_seen(bucket="SWEEP_LEASE", subject=subject) is None


async def test_sweeper_can_be_started_and_stopped_cleanly() -> None:
    sweeper = RateLimitSweeper(interval_seconds=60.0)
    assert sweeper.running is False
    await sweeper.start()
    assert sweeper.running is True
    await sweeper.start()  # 幂等：重复 start 不另起一个任务
    await sweeper.stop()
    assert sweeper.running is False
    await sweeper.stop()  # 重复 stop 也不报错


class _BrokenStore(RateLimitStore):
    async def sweep_all(self, *, before: float) -> int:  # noqa: ARG002 - 故意失败
        raise RuntimeError("db down")


async def test_sweep_failure_is_logged_but_does_not_raise(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """保洁失败不能把服务带崩 —— 记 warning 后照常返回。"""
    sweeper = RateLimitSweeper(store=_BrokenStore(), interval_seconds=60.0)
    with caplog.at_level(logging.WARNING, logger="procurement.ratelimit"):
        removed = await sweeper.run_once()
    assert removed == (0, 0)
    assert any("rate limit sweep failed" in record.message for record in caplog.records)


async def test_sweep_is_idempotent() -> None:
    """连扫两次不会报错，第二次删 0 行。"""
    now = time.time()
    subject = _subject()
    store = RateLimitStore()
    await store.add_event(bucket="SWEEP_IDEMP", subject=subject, amount=1, at=now - RETENTION_SECONDS - 1)

    await sweep_stale(now=now, store=store)
    events, leases = await sweep_stale(now=now, store=store)

    assert events == 0
    assert leases == 0


def test_retention_is_longer_than_any_business_window() -> None:
    """保留期必须**远大于**业务窗口，否则清理会抹掉仍然有效的计数。

    业务侧最长窗口是对话配额的 1 天（`TokenQuota(window_seconds=86_400)`）。
    这里只断言量级关系，不复制那个常量 —— 复制会让两处漂移。
    """
    assert RETENTION_SECONDS >= 7 * 86_400
