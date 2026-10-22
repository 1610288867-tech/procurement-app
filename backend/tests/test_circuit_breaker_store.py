"""P0（2026-10-21）：熔断状态必须**跨进程共享**。

============================ 这一组在防什么 ============================
旧实现把熔断计数放在 `ResilientChatModel` 自己身上，而 `_chat_model()` 每次请求
都 new 一个 —— 计数永远从 0 开始攒，永远攒不满阈值，于是熔断**看起来在工作**、
实际上永远不打开。这类 bug 不会有异常、不会有日志，只会让上游挂掉时全站一起挨打。

所以这里验的不是"函数返回什么"，而是三件只有真库能验的事：
① 另一条连接（另一个 store 实例）能不能看见同一个状态；
② 窗口过去之后，并发请求里**只有一个人**拿到探针；
③ 探针失败会不会立刻重开（而不是重新从 0 攒三次）。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator

import pytest

from app.domain.model_resilience import BreakerConfig, CircuitOpenError
from app.infrastructure.circuit_breaker_store import (
    CircuitBreakerStore,
    PostgresBreaker,
)

pytestmark = pytest.mark.integration

KEY = f"test:breaker:{uuid.uuid4().hex[:10]}"


@pytest.fixture(autouse=True)
async def _clean() -> AsyncIterator[None]:
    store = CircuitBreakerStore()
    await store.reset(KEY)
    yield
    await store.reset(KEY)


async def test_three_failures_open_the_window_and_another_store_sees_it() -> None:
    """攒满阈值 → 开窗；**另一个 store 实例**（= 另一个进程）读到的是同一个状态。"""
    now = time.time()
    writer = CircuitBreakerStore()
    for _ in range(3):
        await writer.record_failure(KEY, failure_threshold=3, now=now)

    wait = await writer.before_call(KEY, recovery_seconds=30.0, now=now + 1)
    assert wait is not None and wait > 0

    # 新实例、新连接池看到的必须是同一份状态
    reader = CircuitBreakerStore()
    snapshot = await reader.snapshot(KEY, now=now + 1)
    assert snapshot["state"] == "OPEN"
    assert snapshot["failures"] == 3
    assert await reader.before_call(KEY, recovery_seconds=30.0, now=now + 1) is not None


async def test_concurrent_callers_admit_exactly_one_probe() -> None:
    """窗口过了，6 个并发请求同时到 —— **只能有一个探针**。

    这一条靠的是 `before_call` 里那条条件 UPDATE（原子抢占），
    而不是"先查再判"：先查再判的话，6 个请求会同时看到"窗口已过"。
    """
    now = time.time()
    store = CircuitBreakerStore()
    await store.record_failure(KEY, failure_threshold=1, now=now)

    # recovery=0：窗口立刻算过，考验的是"抢探针"而不是"等窗口"
    results = await asyncio.gather(
        *[store.before_call(KEY, recovery_seconds=0.0, now=now + 1) for _ in range(6)]
    )
    admitted = [item for item in results if item is None]
    assert len(admitted) == 1, f"应当只放一个探针，实际放了 {len(admitted)} 个"


async def test_success_closes_the_window() -> None:
    now = time.time()
    store = CircuitBreakerStore()
    await store.record_failure(KEY, failure_threshold=1, now=now)
    assert await store.before_call(KEY, recovery_seconds=30.0, now=now) is not None

    await store.record_success(KEY, now=now + 1)

    assert await store.before_call(KEY, recovery_seconds=30.0, now=now + 1) is None
    snapshot = await store.snapshot(KEY, now=now + 1)
    assert snapshot["state"] == "CLOSED"
    assert snapshot["failures"] == 0


async def test_probe_failure_reopens_without_reaccumulating() -> None:
    """探针失败 → 立刻重开（计数保留），而不是回到"再攒 2 次"。"""
    now = time.time()
    store = CircuitBreakerStore()
    await store.record_failure(KEY, failure_threshold=3, now=now)
    await store.record_failure(KEY, failure_threshold=3, now=now)
    await store.record_failure(KEY, failure_threshold=3, now=now)

    # 窗口已过：探针拿到（返回 None）
    assert await store.before_call(KEY, recovery_seconds=0.0, now=now + 1) is None
    # 探针失败（第 4 次失败）→ 立刻重新开窗
    await store.record_failure(KEY, failure_threshold=3, now=now + 2)

    snapshot = await store.snapshot(KEY, now=now + 2)
    assert snapshot["state"] == "OPEN"
    assert snapshot["failures"] == 4
    assert await store.before_call(KEY, recovery_seconds=30.0, now=now + 3) is not None


async def test_postgres_breaker_raises_structured_error_when_open() -> None:
    """装配到请求路径上的那一层：熔断打开要抛**带等待秒数**的异常。"""
    now = time.time()
    store = CircuitBreakerStore()
    breaker = PostgresBreaker(
        store,
        key=KEY,
        config=BreakerConfig(failure_threshold=2, recovery_seconds=60.0),
        clock=lambda: now,
    )
    await breaker.record_failure()
    await breaker.record_failure()

    with pytest.raises(CircuitOpenError) as caught:
        await breaker.before_call()
    assert caught.value.retry_after_seconds > 0

    assert await breaker.state() == "OPEN"
    await breaker.record_success()
    assert await breaker.state() == "CLOSED"
    await breaker.before_call()  # 关闭后放行，不抛
