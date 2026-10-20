"""限流/配额两张表的**独立清理任务**（M17.5 的收尾）。

= = = = = 为什么光有"写入时顺便清"不够 = = = = =
`RateLimitStore.sweep(bucket=…)` 只在**那个桶又有写入**时执行。
于是有一个漏洞：某个用户再也不登录了 → `LOGIN_FAILURE` 桶里他的旧行再也等不到清理；
`rate_limit_events` 就靠"还有别人在写"才勉强不涨。这不是"有界"，是"碰巧有界"。

这个任务做的是**跨桶兜底**：每小时扫一次，删掉超过保留期的所有事件与租约。
它不参与限流判定（判定仍是毫秒级的窗口查询），删多删少都不改变限流语义 ——
保留期（7 天）比任何一个业务窗口都长得多，所以删的只可能是**早就用不到的**行。

= = = = = 为什么是后台任务，而不是 cron / 脚本 = = = = =
本项目的部署形态是"一个 uvicorn 进程 + 一个数据库"，没有调度器可挂。
放进 `lifespan` 的任务还有个好处：**优雅停机时能被取消并等它退出**
（与 M17.1 的排水顺序衔接），不会出现"进程没了、连接还在写"。

任务失败只记 warning、不退出：限流是护栏，清理是保洁 ——
保洁没跑不应该让服务起不来。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time

from app.infrastructure.rate_limit_repo import RateLimitStore, rate_limit_store

logger = logging.getLogger("procurement.ratelimit")

#: 每小时一次。比任何限流窗口都长，频率低到可以忽略对库的压力。
SWEEP_INTERVAL_SECONDS = 3_600.0

#: 保留 7 天。业务窗口最长是对话配额的 1 天 —— 留 7 倍余量，
#: 只为排查时还能看到"上周这个人的用量"，不是为了判定。
RETENTION_SECONDS = 7 * 86_400.0


async def sweep_stale(
    *, now: float | None = None, store: RateLimitStore | None = None
) -> tuple[int, int]:
    """删掉超过保留期的事件与租约，返回 `(事件行数, 租约行数)`。

    `now` 可注入，所以"7 天前"在测试里是一瞬间。
    """
    moment = time.time() if now is None else now
    target = store if store is not None else rate_limit_store
    cutoff = moment - RETENTION_SECONDS
    events = await target.sweep_all(before=cutoff)
    leases = await target.expire_leases(before=cutoff)
    if events or leases:
        logger.info(
            "rate limit sweep events=%d leases=%d retention_days=%.0f",
            events,
            leases,
            RETENTION_SECONDS / 86_400.0,
        )
    return events, leases


class RateLimitSweeper:
    """把 `sweep_stale` 挂成一个可停的后台循环。"""

    def __init__(
        self,
        *,
        store: RateLimitStore | None = None,
        interval_seconds: float = SWEEP_INTERVAL_SECONDS,
    ) -> None:
        self._store = store if store is not None else rate_limit_store
        self._interval = interval_seconds
        self._task: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self.running:
            return
        self._task = asyncio.create_task(self._loop(), name="rate-limit-sweeper")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        # 取消是**预期路径**：停机时循环正停在 sleep 里。吞掉 CancelledError，
        # 但不要吞别的异常 —— 那会把任务自身的 bug 藏起来。
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def run_once(self) -> tuple[int, int]:
        """扫一次。**失败只记 warning** —— 保洁不该让服务挂掉。"""
        try:
            return await sweep_stale(store=self._store)
        except Exception as exc:  # noqa: BLE001 - 保洁失败要吞掉并留证据
            logger.warning("rate limit sweep failed error=%s", type(exc).__name__)
            return (0, 0)

    async def _loop(self) -> None:
        # 先睡再扫：启动瞬间没必要跟"建表/迁移"抢锁，也避免每次重启都打一次库。
        while True:
            await asyncio.sleep(self._interval)
            await self.run_once()
