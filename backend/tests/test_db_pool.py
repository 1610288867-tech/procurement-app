"""M17.2：连接池上限。

两件事必须分开验：

1. **上限真的生效**：`pool_size` / `max_overflow` 是从配置读进来的，
   不是 SQLAlchemy 的默认值 —— 否则"我们以为限了 5"只是一个说法。
2. **池满之后是排队，不是报错**：并发数超过上限时，多出来的请求
   等别人还连接（`pool_timeout` 内成功），而不是立刻抛连接错误。
   这条是 17.2 的验收项原文（"并发超过池上限时排队而不是报错"）。

第 2 条用**独立的引擎**（`pool_size=1, max_overflow=0`）来撞：
拿生产引擎去撞会把池子真的占满，后面的用例全都要排队。
"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import get_settings
from app.database import engine

pytestmark = pytest.mark.integration


def test_engine_pool_uses_configured_limits() -> None:
    """生产引擎的池子上限来自配置，而不是 SQLAlchemy 默认值。"""
    settings = get_settings()
    pool = engine.pool
    # `size()` 是"常驻连接数"，`overflow()` 是"当前溢出数"（空闲时为 0）。
    assert pool.size() == settings.db_pool_size  # type: ignore[attr-defined]
    assert settings.db_pool_size < 10, "池子上限保持个位数：多实例要分摊数据库连接"
    assert settings.db_max_overflow <= 10, "溢出上限也保持个位数"


async def test_pool_full_queues_instead_of_erroring() -> None:
    """池子满（1 个连接、0 溢出）时，第 2、3 个并发会话**排队**而不是报错。"""
    settings = get_settings()
    small = create_async_engine(
        settings.database_url,
        pool_size=1,
        max_overflow=0,
        pool_timeout=5,  # 排队上限；超过它才允许失败
    )
    factory = async_sessionmaker(small, expire_on_commit=False)

    concurrent = 0
    peak = 0
    peak_lock = asyncio.Lock()
    done: list[str] = []

    async def one(name: str) -> None:
        nonlocal concurrent, peak
        async with factory() as session:
            # 会话是**懒**的：不碰 `connection()` 就不会真的从池里取连接，
            # 三个协程会同时"进会话"，此刻计数毫无意义。
            await session.connection()
            async with peak_lock:
                concurrent += 1
                peak = max(peak, concurrent)
            try:
                # 0.15 秒足够让后面两个真的开始等连接
                await session.execute(text("select pg_sleep(0.15)"))
            finally:
                async with peak_lock:
                    concurrent -= 1
            done.append(name)

    try:
        # 三个并发、池子只能给 1 个：后两个必须等，不该抛连接错误
        await asyncio.gather(one("a"), one("b"), one("c"))
    finally:
        await small.dispose()

    assert sorted(done) == ["a", "b", "c"], "排队后三个请求都应完成（不是报错）"
    assert peak == 1, f"峰值并发应当是 1（池上限），实际 {peak}"
