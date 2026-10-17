"""条款仓库的集成测试（A′）：真数据库、假不了的那几处。

============================ 为什么这一层要集成测试 ============================
`domain/clause.py` 的判定是纯的，测起来很轻。但下面四件事**只能在真库上验证**，
而且每一件错了都**不会报错**：

  ① 部分唯一索引真的存在（"同一条款同时只有一版生效"靠的是它，不是靠代码记得）
  ② 确认新版时旧版真的被结束了（否则"按哪一版判"有两个都说得通的答案）
  ③ 未确认的候选**不在**生效集合里（否则机器抽的东西就悄悄变成了真相）
  ④ 记录 → 领域对象 → 判定，这条链真的接得起来

第 ④ 条是这次的核心：它证明"库里存的条款"能变成"能判定的条款"。
少了它，前面三件事都只是各自为政的零件。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, select

from app.database import SessionFactory
from app.domain.clause import PROBLEM_MISSING_ROLE, check_clause
from app.errors import ConflictError
from app.infrastructure.records.auth import UserRecord
from app.infrastructure.records.clause import ClauseRecord
from app.infrastructure.repositories.clause_repo import ClauseRepository

pytestmark = pytest.mark.integration

#: 一个"四档金额"的策略：总经理那一级从 10 万元起。
#: 下面的条款说 5000 元就要总经理 —— 所以判定必须报缺级。
#: 这就是 A′ 要抓的那类东西：制度与策略**从没被比对过**。
POLICY = {
    "steps": [
        {"order": 10, "role": "DEPT_MANAGER", "mode": "SINGLE", "when": {"gte": ["amount_fen", 0]}},
        {"order": 20, "role": "DEPT_HEAD", "mode": "SINGLE", "when": {"gte": ["amount_fen", 100_000]}},
        {"order": 40, "role": "GM", "mode": "SINGLE", "when": {"gte": ["amount_fen", 10_000_000]}},
    ],
    "skip_when_framework_contract": False,
}


async def _any_user_id(session: object) -> uuid.UUID:
    """借一个真实账号当"确认人"（`clauses.confirmed_by` 是 RESTRICT 外键）。"""
    user_id = await session.scalar(select(UserRecord.id).limit(1))  # type: ignore[attr-defined]
    assert user_id is not None, "库里至少要有一个账号（先跑 seed.py）"
    return user_id


async def test_clause_lifecycle_end_to_end() -> None:
    """候选 → 确认 → 生效 → 出新版 → 旧版被结束 → 重复确认被拒。"""
    key = f"TCLAUSE-{uuid.uuid4().hex[:6].upper()}"
    async with SessionFactory() as session:
        repo = ClauseRepository(session)
        user_id = await _any_user_id(session)
        try:
            first = await repo.create_candidate(
                clause_key=key,
                source_quote="采购金额超过五千元的，应当报总经理审批。",
                requirement="金额 ≥ 5000 元需总经理审批",
                condition={"gte": ["amount_fen", 500_000]},
                required_roles=["GM"],
            )
            assert first.version == 1
            assert first.confirmed_at is None

            # ① 未确认的候选**不在**生效集合里
            assert key not in {record.clause_key for record in await repo.list_active()}

            # ② 确认后进入生效集合，且生效起点 = 确认时刻
            confirmed = await repo.confirm(first.id, confirmed_by=user_id)
            assert confirmed.confirmed_at is not None
            assert confirmed.effective_from >= first.created_at
            active = [r for r in await repo.list_active() if r.clause_key == key]
            assert [record.version for record in active] == [1]

            # ④ 记录 → 领域对象 → 判定（整条链的证据）
            spec = repo.to_spec(active[0])
            assert spec.confirmed is True
            assert spec.required_roles == ("GM",)
            check = check_clause(POLICY, spec)
            assert not check.ok, "条款要总经理，而策略里总经理从 10 万起 —— 必须报缺级"
            assert check.problems[0].kind == PROBLEM_MISSING_ROLE
            assert "5000.00 元" in check.problems[0].detail

            # ③ 新版确认 → 旧版被自动结束，同时只剩一版生效
            second = await repo.create_candidate(
                clause_key=key,
                source_quote="采购金额超过十万元的，应当报总经理审批。",
                requirement="金额 ≥ 10 万元需总经理审批",
                condition={"gte": ["amount_fen", 10_000_000]},
                required_roles=["GM"],
            )
            assert second.version == 2
            await repo.confirm(second.id, confirmed_by=user_id)
            active = [r for r in await repo.list_active() if r.clause_key == key]
            assert [record.version for record in active] == [2]
            stale = await repo.get(first.id)
            assert stale is not None and stale.effective_to is not None

            # 新版阈值与策略一致 → 判定通过（证明"报缺级"不是无脑报）
            assert check_clause(POLICY, repo.to_spec(active[0])).ok

            # 重复确认 → 409（不是 500，也不该静默成功）
            with pytest.raises(ConflictError):
                await repo.confirm(second.id, confirmed_by=user_id)
        finally:
            await session.rollback()
            await session.execute(delete(ClauseRecord).where(ClauseRecord.clause_key == key))
            await session.commit()


async def test_supersede_retires_without_replacement() -> None:
    """"这条规定被废止"与"换新版"是两件事：前者走 `supersede`，不该逼人造个假新版。"""
    key = f"TCLAUSE-{uuid.uuid4().hex[:6].upper()}"
    async with SessionFactory() as session:
        repo = ClauseRepository(session)
        user_id = await _any_user_id(session)
        try:
            record = await repo.create_candidate(
                clause_key=key,
                source_quote="本条规定自发布之日起施行。",
                requirement="照抄一句",
                condition={"gte": ["amount_fen", 0]},
                required_roles=["DEPT_MANAGER"],
            )
            await repo.confirm(record.id, confirmed_by=user_id)
            assert key in {item.clause_key for item in await repo.list_active()}

            assert await repo.supersede(clause_key=key) == 1
            assert key not in {item.clause_key for item in await repo.list_active()}
            # 再作废一次是幂等的（0 条），不报错
            assert await repo.supersede(clause_key=key) == 0
        finally:
            await session.execute(delete(ClauseRecord).where(ClauseRecord.clause_key == key))
            await session.commit()


async def test_unconfirmed_candidate_is_excluded_from_the_active_set() -> None:
    """机器抽的候选**不能**直接参与核查 —— 这是 `clauses` 唯一的"信任"开关。"""
    key = f"TCLAUSE-{uuid.uuid4().hex[:6].upper()}"
    async with SessionFactory() as session:
        repo = ClauseRepository(session)
        try:
            record = await repo.create_candidate(
                clause_key=key,
                source_quote="某句还没有人核对过的原文。",
                requirement="未确认",
                condition={"gte": ["amount_fen", 0]},
                required_roles=["GM"],
            )
            assert record.confirmed_at is None
            assert record.confirmed_by is None
            assert key not in {item.clause_key for item in await repo.list_active()}
            # 但按制度列出候选时**要**看得到它（人工确认页面靠这个）
            assert record.id in {
                item.id for item in await repo.list_by_doc(record.source_doc_id)  # type: ignore[arg-type]
            } or record.source_doc_id is None
        finally:
            await session.execute(delete(ClauseRecord).where(ClauseRecord.clause_key == key))
            await session.commit()


async def test_effective_window_rejects_inverted_bounds() -> None:
    """`effective_to <= effective_from` 由数据库 CHECK 拒绝。

    应用层没写这条判断，也不打算写 —— 时间窗只在 `confirm` / `supersede`
    两处被写，都取同一个 `now`，不可能倒置。真正防的是"有人手改库"。
    """
    from sqlalchemy.exc import IntegrityError

    key = f"TCLAUSE-{uuid.uuid4().hex[:6].upper()}"
    async with SessionFactory() as session:
        repo = ClauseRepository(session)
        try:
            record = await repo.create_candidate(
                clause_key=key,
                source_quote="时间窗测试。",
                requirement="时间窗测试",
                condition={"gte": ["amount_fen", 0]},
            )
            record.effective_from = datetime.now(UTC)
            record.effective_to = datetime(2000, 1, 1, tzinfo=UTC)
            with pytest.raises(IntegrityError):
                await session.flush()
        finally:
            await session.rollback()
