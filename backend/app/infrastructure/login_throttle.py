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


class LoginThrottle:
    def __init__(
        self,
        *,
        max_failures: int = 5,
        window_seconds: float = 300.0,
        store: RateLimitStore | None = None,
    ) -> None:
        self._max_failures = max_failures
        self._window_seconds = window_seconds
        self._store = store or rate_limit_store

    async def is_locked(self, username: str, *, now: float) -> bool:
        recent = await self._store.count_events(
            bucket=BUCKET_LOGIN_FAILURE, subject=username, since=now - self._window_seconds
        )
        return recent >= self._max_failures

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
