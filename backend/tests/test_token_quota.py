"""token 配额的测试（M11 增强；M17.5 改为共享存储 → 计数相关用例变集成档）。

这一层要钉住四件事：
**① 窗口过期后配额确实恢复；② 用量未知时按估算记账（不能记 0）；
③ 表有界（不会随用户数无限长大）；④ 两种拒绝给的原因不同** ——
"被限流了"与"问得太快"要说不同的话，否则用户只知道"失败了"。

M17.5 之后 count 落在 PostgreSQL（`rate_limit_events` / `rate_limit_leases`），
隔离方式改成"每个用例用唯一 subject"；`estimate_tokens` 仍是纯函数，留 unit 档。
"""

from __future__ import annotations

import uuid

import pytest

from app.infrastructure.rate_limit_repo import rate_limit_store
from app.infrastructure.token_quota import (
    BUCKET_CHAT_TOKENS,
    TokenQuota,
    estimate_tokens,
)


def _subject() -> str:
    return f"t-quota-{uuid.uuid4().hex[:10]}"


# ================================================================ 估算（纯函数）


@pytest.mark.unit
def test_estimate_is_an_upper_bound_and_never_zero() -> None:
    """估算**只用于配额**，而且永远 ≥ 1 —— 空文本也不该算成 0。

    算成 0 的话，"每次带一个空问题"就能无限刷（虽然业务上问题不能为空，
    但配额层不该依赖上游一定校验过）。
    """
    assert estimate_tokens("") == 1
    assert estimate_tokens("采购管理办法") == 6
    assert estimate_tokens("a" * 100) == 100


# ================================================================ 配额（集成）


@pytest.mark.integration
async def test_under_quota_is_allowed() -> None:
    user = _subject()
    quota = TokenQuota(max_tokens_per_window=1000, window_seconds=100.0, min_interval_seconds=0.0)
    assert await quota.check(user, now=0.0) is None
    await quota.record(user, tokens=400, now=0.0)
    assert await quota.check(user, now=1.0) is None
    assert await quota.remaining_tokens(user, now=1.0) == 600


@pytest.mark.integration
async def test_over_quota_is_rejected_with_a_reason() -> None:
    """**返回的是原因字符串，不是布尔值** —— 调用方要拿它当错误信息给用户。"""
    user = _subject()
    quota = TokenQuota(max_tokens_per_window=1000, window_seconds=100.0, min_interval_seconds=0.0)
    await quota.record(user, tokens=1000, now=0.0)
    reason = await quota.check(user, now=1.0)
    assert reason is not None
    assert "配额" in reason


@pytest.mark.integration
async def test_quota_recovers_after_the_window_expires() -> None:
    """**窗口一过，配额恢复。** 这是"限流"与"封禁"的分界：本功能是限流。"""
    user = _subject()
    quota = TokenQuota(max_tokens_per_window=1000, window_seconds=100.0, min_interval_seconds=0.0)
    await quota.record(user, tokens=1000, now=0.0)
    assert await quota.check(user, now=50.0) is not None, "窗口内应当仍被限"
    assert await quota.check(user, now=101.0) is None, "窗口过了应当恢复"
    assert await quota.used_tokens(user, now=101.0) == 0


@pytest.mark.integration
async def test_min_interval_rejects_rapid_fire_with_a_different_reason() -> None:
    """"问得太快"与"配额用完"必须是**两条不同的提示**。

    否则用户只知道"失败了"，会一直重试 —— 而重试正是要拦住的行为。
    """
    user = _subject()
    quota = TokenQuota(max_tokens_per_window=10_000, window_seconds=100.0, min_interval_seconds=2.0)
    assert await quota.check(user, now=0.0) is None
    reason = await quota.check(user, now=0.5)
    assert reason is not None
    assert "频繁" in reason
    assert "配额" not in reason, "这不是配额问题，不该说成配额"
    assert await quota.check(user, now=2.1) is None


@pytest.mark.integration
async def test_quota_is_per_user() -> None:
    """**按用户隔离**：一个人的用量不该扣到别人头上。"""
    user, other = _subject(), _subject()
    quota = TokenQuota(max_tokens_per_window=100, window_seconds=100.0, min_interval_seconds=0.0)
    await quota.record(user, tokens=100, now=0.0)
    assert await quota.check(user, now=1.0) is not None
    assert await quota.check(other, now=1.0) is None


@pytest.mark.integration
async def test_usage_is_cumulative_within_the_window() -> None:
    """窗口内**累加**：单次很小也拦得住"刷很多次"。"""
    user = _subject()
    quota = TokenQuota(max_tokens_per_window=1000, window_seconds=100.0, min_interval_seconds=0.0)
    for index in range(10):
        assert await quota.check(user, now=float(index)) is None
        await quota.record(user, tokens=100, now=float(index))
    assert await quota.used_tokens(user, now=10.0) == 1000
    assert await quota.check(user, now=11.0) is not None


@pytest.mark.integration
async def test_unknown_usage_must_be_recorded_as_an_estimate_not_zero() -> None:
    """**拿不到用量时要按估算记账，不能记 0。**

    记 0 会让"上游不返回 usage"变成一条**绕过配额的免费通道** ——
    而那恰恰是最该被限制的路径（用量无法核对）。
    """
    user = _subject()
    quota = TokenQuota(max_tokens_per_window=1000, window_seconds=100.0, min_interval_seconds=0.0)
    estimate = estimate_tokens("采购金额超过十万元的应当公开招标。" * 10)
    await quota.record(user, tokens=estimate, now=0.0)
    assert await quota.used_tokens(user, now=1.0) == estimate
    assert estimate > 0


@pytest.mark.integration
async def test_expired_rows_are_swept_so_the_table_stays_bounded() -> None:
    """**表必须有界**：窗口一过，旧行被清掉（不只是"被读不到"）。

    ============================ 这条测试抓到过一个真实缺陷 ============================
    第一版（进程内字典）的惰性清理只在**读某个用户时清那个用户**。于是：
    造 50 个用户、只读其中一个 → 字典里还剩 **49** 个（实测）。
    现在清理是 `sweep(before=now-window)`，对**所有** subject 生效。
    """
    quota = TokenQuota(max_tokens_per_window=1000, window_seconds=10.0, min_interval_seconds=0.0)
    users = [_subject() for _ in range(3)]
    for user in users:
        await quota.record(user, tokens=10, now=0.0)
    trigger = _subject()
    await quota.record(trigger, tokens=1, now=100.0)  # 顺手清掉 <= 90 的行

    for user in users:
        assert (
            await rate_limit_store.count_events(
                bucket=BUCKET_CHAT_TOKENS, subject=user, since=0.0
            )
            == 0
        ), "窗口外的旧用量应当已被清理"
    assert await quota.used_tokens(trigger, now=100.0) == 1


@pytest.mark.integration
async def test_negative_tokens_are_clamped_to_zero() -> None:
    """上游给了负数说明它的 usage 不可信 → 按 0 记（**不抵消**已用量）。"""
    user = _subject()
    quota = TokenQuota(max_tokens_per_window=100, window_seconds=100.0, min_interval_seconds=0.0)
    await quota.record(user, tokens=-500, now=0.0)
    assert await quota.used_tokens(user, now=1.0) == 0


@pytest.mark.integration
async def test_reset_clears_everything_and_is_test_only() -> None:
    """`reset` 只给测试用：生产没有清空入口（那等于给滥用者重置配额的机会）。"""
    user = _subject()
    quota = TokenQuota(max_tokens_per_window=100, window_seconds=100.0, min_interval_seconds=0.0)
    await quota.record(user, tokens=100, now=0.0)
    await quota.reset()
    assert await quota.used_tokens(user, now=0.0) == 0
    assert await quota.check(user, now=0.0) is None
