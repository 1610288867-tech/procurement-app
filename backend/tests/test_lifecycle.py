"""M17.1：优雅停机的排水状态。

三层验：

1. `DrainController` 的计数本身（纯逻辑）；
2. 排水开始后**新请求得到 503 而不是进事务**（走真实中间件）；
3. 在途请求**做完才归零**（`wait_drained` 不会提前返回）。

真正的信号路径（进程收到 CTRL_BREAK → uvicorn 走 lifespan → dispose）
由 `scripts\\shutdown_probe.py` 用子进程验，不在这里 —— 单测里发不出真信号，
能发也不会是"一个真实进程被终止"。
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from app.infrastructure.lifecycle import DRAIN_TIMEOUT_SECONDS, DrainController, drain
from app.main import app

pytestmark = pytest.mark.unit


async def test_track_counts_inflight_until_done() -> None:
    controller = DrainController()
    started = asyncio.Event()
    release = asyncio.Event()

    async def request() -> None:
        async with controller.track():
            started.set()
            await release.wait()

    task = asyncio.create_task(request())
    await started.wait()
    assert controller.inflight == 1

    # 先开始排水，再放行在途请求：wait_drained 必须等它真的做完
    assert controller.begin_drain() == 1
    assert controller.draining is True

    waiter = asyncio.create_task(controller.wait_drained(timeout=5))
    await asyncio.sleep(0.05)
    assert not waiter.done(), "在途请求还没结束，wait_drained 不该返回"

    release.set()
    await task
    drained, remaining = await waiter
    assert (drained, remaining) == (True, 0)
    assert controller.inflight == 0


async def test_wait_drained_times_out_on_stuck_request() -> None:
    """有人在处理却没结束 → 不能无限等，超时后返回剩余数让上层记日志。"""
    controller = DrainController()
    entered = asyncio.Event()
    release = asyncio.Event()

    async def stuck() -> None:
        async with controller.track():
            entered.set()
            await release.wait()

    task = asyncio.create_task(stuck())
    await entered.wait()
    controller.begin_drain()

    drained, remaining = await controller.wait_drained(timeout=0.05)
    assert drained is False and remaining == 1

    release.set()
    await task


async def test_new_request_is_rejected_while_draining() -> None:
    """排水开始后新请求 → 503 `SERVER_DRAINING`（明确可重试，不是空连接错误）。"""
    drain.reset()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        drain.begin_drain()
        try:
            response = await client.get("/health/live")
        finally:
            drain.reset()

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SERVER_DRAINING"
    # 同一个 request_id 要能在响应头里找到，否则日志里对不上这条 503
    assert response.headers["X-Request-Id"] == response.json()["error"]["request_id"]


async def test_normal_request_passes_and_decrements_after_drain_reset() -> None:
    drain.reset()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health/live")
    assert response.status_code == 200
    assert drain.inflight == 0, "请求结束后计数必须归零，否则停机会永远等下去"
    assert DRAIN_TIMEOUT_SECONDS >= 5, "等在途请求的上限别短于一次慢查询"
