"""登录限流（M3 起；M17.5 改为**共享存储**）。

============================ 为什么从进程内字典换成 PostgreSQL ============================
M3 时这里是"进程内字典就够了，不要为这个装 Redis"，前提是**单进程 uvicorn**。
M17.5 把前提改掉了：多 worker / 多实例下，进程内计数各算各的 ——
5 次失败的上限会变成"N 个进程 × 5 次"，限流形同虚设。

换存储时的选型与理由见 [DECISIONS.md] 第九节：**用已有的 PostgreSQL，
不引 Redis**。判据是"本项目已经有一个必须可用的数据库"；多一个活动部件换来的是
运维与排障成本，而这里的并发量（登录失败）低到用 `insert + count(*)` 就足够。

============================ 语义没变 ============================
- 窗口仍是**滑动窗口**（`window_seconds`），不是"自然分钟"；
- 时间仍由调用方传入（epoch 秒），所以测试里"等 5 分钟"是瞬间完成的；
- 登录成功仍要清空计数 —— 否则"输错 4 次，隔很久再错 1 次"会被锁。

============================ 并发安全 ============================
只 INSERT、不 UPDATE；锁定判断是 `count(*)` 聚合。两个实例同时记录失败，
计数不会互相覆盖（没有"读-改-写"）。
"""

from __future__ import annotations

from app.infrastructure.rate_limit_repo import RateLimitStore, rate_limit_store

#: 桶名。一张表装两类限流，靠它区分（见 `records/rate_limit.py`）。
BUCKET_LOGIN_FAILURE = "LOGIN_FAILURE"

#: 锁定窗口内"密码校验"的限频桶：与失败计数分开，记"上次放行校验是什么时候"。
#: 它不是失败记录 —— 登录成功清计数时**不清它**；只有锁定期间才会查它。
BUCKET_LOCKED_VERIFY = "LOGIN_LOCKED_VERIFY"

#: 锁定窗口内两次真实密码校验的最小间隔（口径④，2026-12-21 拍板）。
#: 300 秒窗口 ÷ 60 秒 = 每窗口最多 5 次校验，与原口径（每窗口 5 次失败）
#: 的猜测上限一致；Argon2 一次要跑上百毫秒，不节流的话猜测带宽就等于吞吐。
VERIFY_GAP_SECONDS = 60.0


class LoginThrottle:
    def __init__(
        self,
        *,
        max_failures: int = 5,
        window_seconds: float = 300.0,
        store: RateLimitStore | None = None,
        verify_gap_seconds: float = VERIFY_GAP_SECONDS,
    ) -> None:
        self._max_failures = max_failures
        self._window_seconds = window_seconds
        self._verify_gap = verify_gap_seconds
        self._store = store or rate_limit_store

    async def is_locked(self, username: str, *, now: float) -> bool:
        recent = await self._store.count_events(
            bucket=BUCKET_LOGIN_FAILURE, subject=username, since=now - self._window_seconds
        )
        return recent >= self._max_failures

    async def take_verify_lease(self, username: str, *, now: float) -> float | None:
        """锁定窗口内的**密码校验限频**：每 `verify_gap_seconds` 放行一次真实校验。

        返回 `None` = 放行（这次可以跑 Argon2）；返回数字 = 还要等几秒（直接 429，
        连 Argon2 都不跑）。原子性由 `rate_limit_leases` 的条件更新保证，
        多实例并发时后到者拿不到 RETURNING 行 —— 与任务配额闸门同一机制。
        """
        return await self._store.take_lease(
            bucket=BUCKET_LOCKED_VERIFY,
            subject=username,
            now=now,
            gap_seconds=self._verify_gap,
        )

    async def retry_after(self, username: str, *, now: float) -> float:
        """锁定还要多久解除（秒，≥0）。

        滑动窗口的解锁时刻 = 窗口内**最早**一条失败 + 窗口长度；
        429 响应的 `Retry-After` 用它，客户端不用猜（审查 2A.4，2026-12-22）。
        """
        oldest = await self._store.oldest_event_at(
            bucket=BUCKET_LOGIN_FAILURE,
            subject=username,
            since=now - self._window_seconds,
        )
        if oldest is None:
            return 0.0
        return max(0.0, oldest + self._window_seconds - now)

    async def record_failure(self, username: str, *, now: float) -> None:
        await self._store.add_event(
            bucket=BUCKET_LOGIN_FAILURE, subject=username, amount=0, at=now
        )
        # 机会式清理：把窗口外的旧行删掉，表不会随攻击者换用户名无限长大。
        # 放在写入之后（而不是只读路径），因为读路径在每次登录都会被调用，
        # 而 DELETE 的代价不该压在正常登录上。
        await self._store.sweep(
            bucket=BUCKET_LOGIN_FAILURE, before=now - self._window_seconds
        )

    async def clear(self, username: str) -> None:
        """登录成功就清空 —— 否则输错 4 次之后隔很久再错 1 次也会被锁。"""
        await self._store.clear(bucket=BUCKET_LOGIN_FAILURE, subject=username)

    async def tracked_users(self, *, now: float) -> int:
        """窗口内被跟踪的账号数。给测试用，顺便证明表不会无限长大。"""
        return await self._store.tracked_subjects(
            bucket=BUCKET_LOGIN_FAILURE, since=now - self._window_seconds
        )

    async def reset(self) -> None:
        """清空全部记录。**只给测试用** —— 生产代码没有清空入口
        （清空等于给攻击者一个重置计数的机会）。"""
        await self._store.reset_all()


#: 应用级单例。测试要隔离状态时自己 new 一个（指向同一张表）。
login_throttle = LoginThrottle()
