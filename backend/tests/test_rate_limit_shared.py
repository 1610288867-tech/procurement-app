"""M17.5 验收：限流/配额在**共享存储**上真的成立（不是进程内 dict）。

四条要钉住的事，正好对应"多实例部署"会暴露的四种错法：

| 要钉住 | 进程内 dict 会怎么错 |
| --- | --- |
| 两个实例共享同一份计数 | 各算各的，N 个副本等于把额度放大 N 倍 |
| 并发写入不丢计数 | `+=` 读到旧值再写回，并发下少记 |
| 最小间隔只放行一个（原子租约） | "先查再写"留竞态窗口，连点能穿过去 |
| 进程重启后仍生效 | 重启即清零，等于给滥用者一个免费通道 |

复用 `rate_limit_store` 的单例，但**每个用例用自己的 bucket / subject**，
所以不需要清表（也不该清表：清表会让并行的用例互相干扰）。
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import SessionFactory, settings
from app.infrastructure.rate_limit_repo import RateLimitStore

pytestmark = pytest.mark.integration


def _subject() -> str:
    return f"t-rl-{uuid.uuid4().hex[:12]}"


async def test_two_instances_see_the_same_counter() -> None:
    """两个 `RateLimitStore` 各自持有会话工厂，但读的是同一张表。"""
    subject = _subject()
    first = RateLimitStore()
    second = RateLimitStore()
    await first.add_event(bucket="SHARED_TEST", subject=subject, amount=7, at=1000.0)

    assert await second.count_events(bucket="SHARED_TEST", subject=subject, since=0.0) == 1
    assert await second.sum_events(bucket="SHARED_TEST", subject=subject, since=0.0) == 7


async def test_concurrent_writes_do_not_lose_counts() -> None:
    """20 个并发写入必须一条不少 —— 计数若靠"读-改-写"就会少记。"""
    subject = _subject()
    store = RateLimitStore()
    await asyncio.gather(
        *(store.add_event(bucket="SHARED_TEST", subject=subject, amount=1, at=1000.0) for _ in range(20))
    )
    assert await store.count_events(bucket="SHARED_TEST", subject=subject, since=0.0) == 20
    assert await store.sum_events(bucket="SHARED_TEST", subject=subject, since=0.0) == 20


async def test_min_interval_lease_admits_exactly_one_concurrent_caller() -> None:
    """原子租约：同一瞬间 10 个请求，只有 1 个拿到（其余拿到"还要等几秒"）。"""
    subject = _subject()
    store = RateLimitStore()
    results = await asyncio.gather(
        *(
            store.take_lease(
                bucket="SHARED_LEASE", subject=subject, now=1000.0, gap_seconds=2.0
            )
            for _ in range(10)
        )
    )
    admitted = [item for item in results if item is None]
    rejected = [item for item in results if item is not None]
    assert len(admitted) == 1, f"只该放行一个，实际 {len(admitted)}"
    assert len(rejected) == 9
    assert all(wait is not None and wait > 0 for wait in rejected)


async def test_expired_rows_are_swept_and_leases_expire() -> None:
    """过期清理：事件按窗口清、租约按更长的窗口清（租约没有窗口语义）。"""
    subject = _subject()
    store = RateLimitStore()
    await store.add_event(bucket="SHARED_TEST", subject=subject, amount=1, at=1000.0)
    await store.take_lease(bucket="SHARED_LEASE", subject=subject, now=1000.0, gap_seconds=0.0)

    removed = await store.sweep(bucket="SHARED_TEST", before=2000.0)
    assert removed >= 1
    assert await store.count_events(bucket="SHARED_TEST", subject=subject, since=0.0) == 0

    leases = await store.expire_leases(before=2000.0)
    assert leases >= 1


async def test_counter_survives_a_process_restart() -> None:
    """重启后仍生效：换一个引擎（模拟新进程）也能读到之前的计数。

    这是"共享存储"与"进程内 dict"最本质的差别 —— 也是这条验收项的由来。
    """
    subject = _subject()
    await rate_limit_store_free().add_event(
        bucket="RESTART_TEST", subject=subject, amount=5, at=1000.0
    )

    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    try:
        fresh = RateLimitStore(async_sessionmaker(engine, expire_on_commit=False))
        assert await fresh.sum_events(bucket="RESTART_TEST", subject=subject, since=0.0) == 5
    finally:
        await engine.dispose()


def rate_limit_store_free() -> RateLimitStore:
    """共享存储的另一个句柄（显式传会话工厂，证明不依赖模块级单例的实现细节）。"""
    return RateLimitStore(SessionFactory)
