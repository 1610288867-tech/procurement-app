"""共享熔断状态的存储层（P0 加固，2026-10-21）。

============================ 为什么和 `rate_limit_repo.py` 同一个模式 ============================
熔断状态必须在**请求事务之外**独立提交：模型调用失败时，业务事务往往要回滚，
跟着回滚的失败计数等于"错了不算数"，熔断就永远不会打开。所以这里自己开会话、
自己提交，与 `audit_sink.py` / `rate_limit_repo.py` 一致。

============================ 两次查询的竞态是怎么消掉的 ============================
`before_call` 不是"先读状态再决定"，而是：

    ① `UPDATE … WHERE opened_at + 窗口 <= now AND (probe_until IS NULL OR <= now)`
       —— 只有**一个**事务能抢到探针位（条件更新，服务端序列化）；
    ② 抢到 → 放行；没抢到 → 再读一次，看是"窗口还开着"还是"别人在探针"。

所以"窗口过了就放一个探针"在 SQL 里是原子的，不需要分布式锁，
也不会出现"两实例同时放行两个探针"。
"""

from __future__ import annotations

import time
from collections.abc import Callable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database import SessionFactory
from app.domain.model_resilience import (
    DECISION_ALLOW,
    STATE_CLOSED,
    STATE_OPEN,
    BreakerConfig,
    BreakerRow,
    CircuitOpenError,
    after_failure,
    decide_after_claim,
)


class CircuitBreakerStore:
    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession] | None = None
    ) -> None:
        self._session_factory = session_factory or SessionFactory

    # ---------------------------------------------------------------- 调用前
    async def before_call(
        self,
        key: str,
        *,
        recovery_seconds: float,
        probe_lease_seconds: float = 5.0,
        now: float,
    ) -> float | None:
        """放行返回 None；否则返回"还要等几秒"。

        `probe_lease_seconds` 是探针的租约（不是它的超时）：
        探针请求如果卡住，租约到点后别的请求可以再试 —— 否则一个挂死的探针
        会把熔断永远锁在 HALF_OPEN。
        """
        async with self._session_factory() as session:
            claimed = await session.execute(
                text(
                    "update circuit_breaker_state "
                    "set probe_until = to_timestamp(:claim_until), "
                    "    updated_at = to_timestamp(:now) "
                    "where key = :key "
                    "  and opened_at is not null "
                    "  and opened_at + make_interval(secs => :recovery) <= to_timestamp(:now) "
                    "  and (probe_until is null or probe_until <= to_timestamp(:now)) "
                    "returning failures, opened_at, probe_until"
                ),
                {
                    "key": key,
                    "now": now,
                    "claim_until": now + probe_lease_seconds,
                    "recovery": recovery_seconds,
                },
            )
            row = claimed.first()
            await session.commit()
            if row is not None:
                return None

        async with self._session_factory() as session:
            found = await session.execute(
                text(
                    "select failures, "
                    "       extract(epoch from opened_at) as opened_at, "
                    "       extract(epoch from probe_until) as probe_until "
                    "from circuit_breaker_state where key = :key"
                ),
                {"key": key},
            )
            fetched = found.first()

        if fetched is None:
            # 从没失败过：放行。**不在这里插行** —— 第一次失败时再插，
            # 免得每个正常请求都写一次表。
            return None

        state = BreakerRow(
            failures=int(fetched.failures),
            opened_at=float(fetched.opened_at) if fetched.opened_at is not None else None,
            probe_until=(
                float(fetched.probe_until) if fetched.probe_until is not None else None
            ),
        )
        decision, wait = decide_after_claim(
            state, now=now, recovery_seconds=recovery_seconds
        )
        return None if decision == DECISION_ALLOW else wait

    # ---------------------------------------------------------------- 记账
    async def record_failure(
        self, key: str, *, failure_threshold: int, now: float
    ) -> None:
        """失败 +1；到阈值（或探针失败）就打开窗口。

        ⚠️ 为什么写 `cast(:opened_at as double precision)` 而不是 `:opened_at::double precision`：
        `text()` 的绑定参数正则有 `(?!:)` 这条负向前瞻（正是为了区分 `::` 转换），
        于是 `:opened_at::double precision` **不会被识别成参数**，原样发给数据库 ——
        报错是 `syntax error at or near ":"`，看着像表结构坏了，实际是这处写法。
        同类坑：任何"绑定参数紧跟 `::`"的地方都要改成 `cast(...)`。

        ============================ 为什么这里用 `FOR UPDATE` ============================
        "要不要打开窗口"是纯函数 `after_failure` 的判据（有单测覆盖）。
        为了**不让同一套判据在 SQL 里再写一遍**，这里用行锁把"读-算-写"串起来：
        并发下第二个事务会等第一个提交，然后基于新计数再算 —— 不会丢一次失败。
        行不存在时插入，插入也走同一个纯函数（previous = 空状态）。
        """
        async with self._session_factory() as session:
            found = await session.execute(
                text(
                    "select failures, extract(epoch from opened_at) as opened_at "
                    "from circuit_breaker_state where key = :key for update"
                ),
                {"key": key},
            )
            row = found.first()
            current = (
                BreakerRow(
                    failures=int(row.failures),
                    opened_at=(
                        float(row.opened_at) if row.opened_at is not None else None
                    ),
                )
                if row is not None
                else BreakerRow()
            )
            nxt = after_failure(current, now=now, failure_threshold=failure_threshold)

            if row is None:
                await session.execute(
                    text(
                        "insert into circuit_breaker_state "
                        "  (key, failures, opened_at, probe_until, updated_at) "
                        "values (:key, :failures, "
                        "        case when cast(:opened_at as double precision) is null then null "
                        "             else to_timestamp(:opened_at) end, "
                        "        null, to_timestamp(:now))"
                    ),
                    {
                        "key": key,
                        "failures": nxt.failures,
                        "opened_at": nxt.opened_at,
                        "now": now,
                    },
                )
            else:
                await session.execute(
                    text(
                        "update circuit_breaker_state set "
                        "  failures = :failures, "
                        "  opened_at = case when cast(:opened_at as double precision) is null then null "
                        "                    else to_timestamp(:opened_at) end, "
                        "  probe_until = null, "
                        "  updated_at = to_timestamp(:now) "
                        "where key = :key"
                    ),
                    {
                        "key": key,
                        "failures": nxt.failures,
                        "opened_at": nxt.opened_at,
                        "now": now,
                    },
                )
            await session.commit()

    async def record_success(self, key: str, *, now: float) -> None:
        async with self._session_factory() as session:
            await session.execute(
                text(
                    "update circuit_breaker_state "
                    "set failures = 0, opened_at = null, probe_until = null, "
                    "    updated_at = to_timestamp(:now) "
                    "where key = :key"
                ),
                {"key": key, "now": now},
            )
            await session.commit()

    # ---------------------------------------------------------------- 观测
    async def snapshot(self, key: str, *, now: float) -> dict[str, object]:
        async with self._session_factory() as session:
            found = await session.execute(
                text(
                    "select failures, "
                    "       extract(epoch from opened_at) as opened_at, "
                    "       extract(epoch from probe_until) as probe_until "
                    "from circuit_breaker_state where key = :key"
                ),
                {"key": key},
            )
            row = found.first()
        if row is None:
            return {"key": key, "failures": 0, "state": "CLOSED", "wait_seconds": 0.0}
        state = BreakerRow(
            failures=int(row.failures),
            opened_at=float(row.opened_at) if row.opened_at is not None else None,
            probe_until=float(row.probe_until) if row.probe_until is not None else None,
        )
        decision, wait = decide_after_claim(state, now=now, recovery_seconds=30.0)
        return {
            "key": key,
            "failures": state.failures,
            "state": "CLOSED" if decision == DECISION_ALLOW else "OPEN",
            "wait_seconds": round(wait, 1),
        }

    async def reset(self, key: str) -> None:
        """测试用：把某个 key 清掉。"""
        async with self._session_factory() as session:
            await session.execute(
                text("delete from circuit_breaker_state where key = :key"), {"key": key}
            )
            await session.commit()


class PostgresBreaker:
    """`BreakerPort` 的数据库实现：状态跨进程可见。

    装配点在 `boundaries/http/knowledge.py` 的 `_chat_model()`。**每次请求 new 一个
    这个对象没问题** —— 它自己不持有状态，状态在 `CircuitBreakerStore` 指向的表里；
    而旧实现（进程内 `CircuitBreaker`）每次 new 等于每次清零，是这次要修的那个 bug。
    """

    def __init__(
        self,
        store: CircuitBreakerStore,
        *,
        key: str,
        config: BreakerConfig | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._store = store
        self._key = key
        self._config = config or BreakerConfig()
        self._clock = clock

    async def before_call(self) -> None:
        wait = await self._store.before_call(
            self._key,
            recovery_seconds=self._config.recovery_seconds,
            now=self._clock(),
        )
        if wait is not None:
            raise CircuitOpenError(retry_after_seconds=wait)

    async def record_success(self) -> None:
        await self._store.record_success(self._key, now=self._clock())

    async def record_failure(self) -> None:
        await self._store.record_failure(
            self._key,
            failure_threshold=self._config.failure_threshold,
            now=self._clock(),
        )

    async def state(self) -> str:
        snapshot = await self._store.snapshot(self._key, now=self._clock())
        return STATE_CLOSED if snapshot["state"] == STATE_CLOSED else STATE_OPEN


#: 默认存储（自己开会话、自己提交，理由见模块 docstring）
breaker_store = CircuitBreakerStore()


def shared_breaker(key: str, *, store: CircuitBreakerStore | None = None) -> PostgresBreaker:
    """拿一个指向**共享状态**的熔断器。"""
    return PostgresBreaker(store or breaker_store, key=key)
