"""共享限流 / 配额的存储层（M17.5）。

**为什么不是仓库方法**：仓库层遵守"只 flush 不 commit"，事务边界在协调者手里；
但限流计数必须在**请求事务之外**独立提交 —— 登录失败时业务事务会随 401 回滚，
跟着回滚的失败计数等于"错了不算数"。所以这里与 `audit_sink.py` 同一个模式：
自己开会话、自己提交。

**为什么是 PostgreSQL 而不是 Redis**：见 [DECISIONS.md] 第九节。一句话是
"本项目已经有一个必须可用的数据库，多实例共享状态用它可以不新增活动部件"。

**并发安全靠什么**：

    events  —— 只 INSERT。计数是 `count(*)` / `sum(amount)` 聚合出来的，
               两个实例同时插不会互相覆盖（没有"读-改-写"）。
    leases  —— 一条 `INSERT ... ON CONFLICT DO UPDATE ... WHERE` 的条件更新，
               服务端保证只有一个事务能把 `last_at` 推到 `now`。

时间统一是 **epoch 秒**（与 `time.time()` 一致），SQL 里用 `to_timestamp()`
落到 `timestamptz`。这样调用方和测试都不用处理时区字符串，也不依赖 Python 时钟
与数据库时钟谁快谁慢 —— 谁记录就以谁传进来的数为准。
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database import SessionFactory


class RateLimitStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession] | None = None) -> None:
        self._session_factory = session_factory or SessionFactory

    # ---------------------------------------------------------------- events
    async def add_event(
        self, *, bucket: str, subject: str, amount: int, at: float
    ) -> None:
        async with self._session_factory() as session:
            await session.execute(
                text(
                    "insert into rate_limit_events (bucket, subject, amount, occurred_at) "
                    "values (:bucket, :subject, :amount, to_timestamp(:at))"
                ),
                {"bucket": bucket, "subject": subject, "amount": max(0, amount), "at": at},
            )
            await session.commit()

    async def count_events(self, *, bucket: str, subject: str, since: float) -> int:
        async with self._session_factory() as session:
            result = await session.execute(
                text(
                    "select count(*) from rate_limit_events "
                    "where bucket = :bucket and subject = :subject "
                    "and occurred_at > to_timestamp(:since)"
                ),
                {"bucket": bucket, "subject": subject, "since": since},
            )
            return int(result.scalar_one())

    async def sum_events(self, *, bucket: str, subject: str, since: float) -> int:
        async with self._session_factory() as session:
            result = await session.execute(
                text(
                    "select coalesce(sum(amount), 0) from rate_limit_events "
                    "where bucket = :bucket and subject = :subject "
                    "and occurred_at > to_timestamp(:since)"
                ),
                {"bucket": bucket, "subject": subject, "since": since},
            )
            return int(result.scalar_one())

    async def clear(self, *, bucket: str, subject: str) -> None:
        async with self._session_factory() as session:
            await session.execute(
                text(
                    "delete from rate_limit_events "
                    "where bucket = :bucket and subject = :subject"
                ),
                {"bucket": bucket, "subject": subject},
            )
            await session.commit()

    async def sweep(self, *, bucket: str, before: float) -> int:
        """删掉窗口外的事件。返回删了几行（给测试与日志用）。"""
        async with self._session_factory() as session:
            result = await session.execute(
                text(
                    "delete from rate_limit_events "
                    "where bucket = :bucket and occurred_at <= to_timestamp(:before)"
                ),
                {"bucket": bucket, "before": before},
            )
            await session.commit()
            # `Result` 的静态类型里没有 `rowcount`（只有 CursorResult 有），
            # 但 delete 走的就是它 —— 用 getattr 取，缺了就当 0 行。
            return int(getattr(result, "rowcount", 0) or 0)

    async def sweep_all(self, *, before: float) -> int:
        """删掉**所有 bucket** 里早于 `before` 的事件。

        和 `sweep(bucket=…)` 的分工：那个是"写入时顺手清自己这一桶"，
        只在那个桶还有人来的时候才会发生。某个桶**没人来了**（例如某人再也不登录），
        它的旧行就再也没人清 —— 由定时任务调这个兜底。
        """
        async with self._session_factory() as session:
            result = await session.execute(
                text("delete from rate_limit_events where occurred_at <= to_timestamp(:before)"),
                {"before": before},
            )
            await session.commit()
            return int(getattr(result, "rowcount", 0) or 0)

    async def tracked_subjects(self, *, bucket: str, since: float) -> int:
        async with self._session_factory() as session:
            result = await session.execute(
                text(
                    "select count(distinct subject) from rate_limit_events "
                    "where bucket = :bucket and occurred_at > to_timestamp(:since)"
                ),
                {"bucket": bucket, "since": since},
            )
            return int(result.scalar_one())

    async def oldest_event_at(self, *, bucket: str, subject: str, since: float) -> float | None:
        """窗口内**最早**一条事件的时刻（epoch 秒）；窗口内没有则 None。

        "锁定还要多久"只能由它算：滑动窗口的解锁时刻 =
        最早一条窗口内失败 + 窗口长度（审查 2A.4，2026-12-22）。
        """
        async with self._session_factory() as session:
            result = await session.execute(
                text(
                    "select extract(epoch from min(occurred_at)) from rate_limit_events "
                    "where bucket = :bucket and subject = :subject "
                    "and occurred_at > to_timestamp(:since)"
                ),
                {"bucket": bucket, "subject": subject, "since": since},
            )
            value = result.scalar_one_or_none()
            return None if value is None else float(value)

    # ---------------------------------------------------------------- leases
    async def take_lease(
        self, *, bucket: str, subject: str, now: float, gap_seconds: float
    ) -> float | None:
        """原子地"占一次"。放行返回 `None`；否则返回**还要等几秒**。

        条件更新写在 `ON CONFLICT ... DO UPDATE ... WHERE` 里：两个实例同时来，
        PostgreSQL 会让后到的那个重新评估 WHERE（此时 `last_at` 已被前一个推到 `now`），
        于是它拿不到 RETURNING 行 —— 不需要 `select ... for update`，也没有竞态窗口。
        """
        async with self._session_factory() as session:
            result = await session.execute(
                text(
                    "insert into rate_limit_leases (bucket, subject, last_at) "
                    "values (:bucket, :subject, to_timestamp(:now)) "
                    "on conflict (bucket, subject) do update "
                    "set last_at = to_timestamp(:now) "
                    "where rate_limit_leases.last_at <= to_timestamp(:now - :gap) "
                    "returning last_at"
                ),
                {"bucket": bucket, "subject": subject, "now": now, "gap": gap_seconds},
            )
            granted = result.first() is not None
            await session.commit()
            if granted:
                return None
            last = await self.last_seen(bucket=bucket, subject=subject)
            if last is None:  # pragma: no cover - 拿不到行说明刚被别的实例删了
                return float(gap_seconds)
            return max(0.0, float(gap_seconds) - (now - last))

    async def last_seen(self, *, bucket: str, subject: str) -> float | None:
        async with self._session_factory() as session:
            result = await session.execute(
                text(
                    "select extract(epoch from last_at) from rate_limit_leases "
                    "where bucket = :bucket and subject = :subject"
                ),
                {"bucket": bucket, "subject": subject},
            )
            value = result.scalar_one_or_none()
            return None if value is None else float(value)

    # ---------------------------------------------------------------- 测试用
    async def reset_all(self) -> None:
        """清空两张表。**只给测试用** —— 线上清空等于送攻击者一次重置。"""
        async with self._session_factory() as session:
            await session.execute(text("delete from rate_limit_events"))
            await session.execute(text("delete from rate_limit_leases"))
            await session.commit()

    async def expire_leases(self, *, before: float) -> int:
        """删掉长期没动的 lease 行，防表随用户数长大（机会式调用）。"""
        async with self._session_factory() as session:
            result = await session.execute(
                text("delete from rate_limit_leases where last_at <= to_timestamp(:before)"),
                {"before": before},
            )
            await session.commit()
            # `Result` 的静态类型里没有 `rowcount`（只有 CursorResult 有），
            # 但 delete 走的就是它 —— 用 getattr 取，缺了就当 0 行。
            return int(getattr(result, "rowcount", 0) or 0)


#: 应用级单例。测试要隔离状态时用不同的 subject，或调 `reset_all()`。
rate_limit_store = RateLimitStore()
