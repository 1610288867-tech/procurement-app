"""登录限流的测试（M3 起；M17.5 改为共享存储 → 从纯单测变成集成档）。

M17.5 之前这里是"进程内字典 + 每个用例前清空"，现在计数在 PostgreSQL 的
`rate_limit_events` 里，**隔离方式换了**：每个用例用唯一账号名
（`t-throttle-<uuid>`），键天然独立 —— 这也是线上多实例看到的样子：
同一个库、同一张表、不同 subject。

时间仍由调用方传入（epoch 秒），所以"等 5 分钟"在测试里是瞬间完成的。
"""

from __future__ import annotations

import uuid

import pytest

from app.infrastructure.login_throttle import BUCKET_LOGIN_FAILURE, LoginThrottle
from app.infrastructure.rate_limit_repo import rate_limit_store

pytestmark = pytest.mark.integration


@pytest.fixture
def throttle() -> LoginThrottle:
    return LoginThrottle(max_failures=5, window_seconds=300.0)


@pytest.fixture
def username() -> str:
    return f"t-throttle-{uuid.uuid4().hex[:10]}"


async def test_not_locked_before_the_threshold(throttle: LoginThrottle, username: str) -> None:
    for index in range(4):
        await throttle.record_failure(username, now=1000.0 + index)
    assert await throttle.is_locked(username, now=1010.0) is False


async def test_locked_after_five_failures(throttle: LoginThrottle, username: str) -> None:
    """验收：连错 5 次后第 6 次返回 429（而不是 401）。"""
    for index in range(5):
        await throttle.record_failure(username, now=1000.0 + index)
    assert await throttle.is_locked(username, now=1010.0) is True


async def test_successful_login_clears_the_counter(
    throttle: LoginThrottle, username: str
) -> None:
    for index in range(5):
        await throttle.record_failure(username, now=1000.0 + index)
    await throttle.clear(username)
    assert await throttle.is_locked(username, now=1010.0) is False


async def test_window_expiry_unlocks_the_account(
    throttle: LoginThrottle, username: str
) -> None:
    """窗口过期后恢复 —— 这是"限流"与"封禁"的分界。"""
    for index in range(5):
        await throttle.record_failure(username, now=1000.0 + index)
    assert await throttle.is_locked(username, now=1400.0) is False


async def test_failures_of_other_users_do_not_lock_me(
    throttle: LoginThrottle, username: str
) -> None:
    other = f"{username}-other"
    for index in range(5):
        await throttle.record_failure(other, now=1000.0 + index)
    assert await throttle.is_locked(username, now=1010.0) is False


async def test_stale_rows_are_swept_so_the_table_stays_bounded(
    throttle: LoginThrottle, username: str
) -> None:
    """窗口外的旧行要被清掉 —— 否则攻击者换用户名就能让表无限长大。

    清理由 `record_failure` 顺带做（`sweep(before=now-window)`）：
    这里在"很久以后"再记一次失败，然后直接数库里的行。
    """
    await throttle.record_failure(username, now=1000.0)
    await throttle.record_failure(username, now=2000.0)  # 顺手清掉 <= 1700 的行
    remaining = await rate_limit_store.count_events(
        bucket=BUCKET_LOGIN_FAILURE, subject=username, since=0.0
    )
    assert remaining == 1, "窗口外的旧失败记录应当已被清理"


async def test_reset_clears_every_account(throttle: LoginThrottle, username: str) -> None:
    """测试之间的隔离靠它 —— 单例状态不清，一个用例能把另一个用例的账号锁死。"""
    await throttle.record_failure(username, now=1000.0)
    await throttle.record_failure(f"{username}-b", now=1000.0)
    await throttle.reset()
    assert (
        await rate_limit_store.count_events(
            bucket=BUCKET_LOGIN_FAILURE, subject=username, since=0.0
        )
        == 0
    )
