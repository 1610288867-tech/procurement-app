"""优雅停机的"排水"状态（M17.1）。

============================ 停机要按顺序做三件事 ============================
1. **停止接新请求**：进程收到终止信号后，新请求不该再进入事务；
2. **等在途请求做完**：它们正拿着数据库连接写数据，此时 `dispose()` 会
   把连接从脚下抽走 —— 表现是"请求 500 / 事务被砍"，而不是"没数据"；
3. **释放连接池**：`engine.dispose()` 把连接还给 PostgreSQL。

顺序颠倒的后果不是"慢一点"，是**正在提交的请求被掐断**。所以这里的
`drain` 只管一件事：**让"还在处理的请求数"变成一个可观测的值**，
由 `main.py` 的中间件与 lifespan 按上面的顺序使用它。

============================ 为什么不用框架自带的能力 ============================
uvicorn 自己会"停止接受新连接、等在途请求完成后再跑 lifespan 收尾"，
所以严格说第 1、2 步它已经做了。但这个保证**只在 uvicorn 里成立**：
换 ASGI 服务器、用 TestClient、或有人把 app 挂在别的进程模型下，
"谁在等在途请求"就没有人回答了。把计数放在应用里，
上述三种情况下 `dispose()` 之前都能先看到它归零 —— 这是可验证的部分。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

logger = logging.getLogger("procurement.shutdown")

#: 等在途请求的上限。超过它就不再等（继续等会把停机拖成"卡死"）：
#: 留一个**写死**的常数而不是配置项 —— 它没有环境差异，只是"别无限等"。
DRAIN_TIMEOUT_SECONDS = 10.0


class DrainController:
    """在途请求计数 + "是否已开始排水"。

    `asyncio.Event` 在 import 时创建就可以：3.10 起它不再绑定事件循环
    （第一次 `wait()` 时才绑定），而这里的事件循环只有一个。
    """

    def __init__(self) -> None:
        self._draining = False
        self._inflight = 0
        self._drained = asyncio.Event()
        self._drained.set()

    @property
    def draining(self) -> bool:
        return self._draining

    @property
    def inflight(self) -> int:
        return self._inflight

    def begin_drain(self) -> int:
        """标记"不再接新请求"，返回此刻仍在处理的请求数（写进停机日志）。"""
        self._draining = True
        if self._inflight == 0:
            self._drained.set()
        else:
            self._drained.clear()
        return self._inflight

    @asynccontextmanager
    async def track(self) -> AsyncIterator[None]:
        """包住一个请求：进出各记一次（异常路径也记，否则计数会永久泄漏）。"""
        self._inflight += 1
        self._drained.clear()
        try:
            yield
        finally:
            self._inflight -= 1
            if self._inflight == 0:
                self._drained.set()

    async def wait_drained(self, timeout: float = DRAIN_TIMEOUT_SECONDS) -> tuple[bool, int]:
        """等在途请求归零。返回 (是否等到, 剩余数)。"""
        try:
            await asyncio.wait_for(self._drained.wait(), timeout)
        except TimeoutError:
            logger.warning("shutdown drain timeout remaining=%d", self._inflight)
            return False, self._inflight
        return True, 0

    def reset(self) -> None:
        """测试用：恢复成"没在排水、也没人处理请求"的初始状态。"""
        self._draining = False
        self._inflight = 0
        self._drained.set()


#: 进程级单例。中间件与 lifespan 必须看**同一个**实例，否则计数对不上。
drain = DrainController()
