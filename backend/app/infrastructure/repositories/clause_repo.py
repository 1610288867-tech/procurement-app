"""条款仓库（A′）。

============================ 这一层只做两件事 ============================
① 搬运：把候选/确认状态写进 `clauses`，查询"现在生效的有哪些"。
   只 `flush()`，**不 `commit()`** —— 事务边界在用例层（AGENTS 第五章第 2 条）。

② 判定"确认新版时旧版在哪一刻结束"。这不是搬运，但**必须**放在这里，
   因为它与 `uq_clauses_active_confirmed` 这条部分唯一索引直接耦合：
   不结束旧版，插入就撞索引；而"撞索引"在应用层看起来是一个 500，
   排查方向会指向数据库而不是"你忘了结束上一版"。

============================ 确认时间 = 生效起点 ============================
`effective_from` 在插入时是 `now()`（候选被抽出来的时刻）。但候选可能躺三天才被确认。
若确认时不把 `effective_from` 改成**确认时刻**，新版的时间窗就会与旧版重叠 ——
于是"某张单据该按哪一版判"这个问题会有两个都说得通的答案。

所以 `confirm()` 做三件事，顺序固定：

    ① 结束旧的生效版本（`effective_to = now`）
    ② 这一版的 `effective_from = now`   ← 同一时刻，边界严丝合缝
    ③ 写 `confirmed_at` / `confirmed_by`

反过来说：**未确认的条款不在生效集合里**（`list_active` 先过滤 `confirmed_at`），
这与"机器抽的条款不能当真相"是同一条纪律。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any, cast

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.clause import ClauseSpec
from app.errors import ConflictError, NotFoundError
from app.infrastructure.records.clause import ClauseRecord


class ClauseRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def db_clock(self) -> datetime:
        """数据库的"现在"。

        条款的时间窗**只认数据库时钟**，不认 `datetime.now()`：
        `created_at` 来自服务端默认值 `now()`，Python 进程与数据库是两个时钟。
        实测两者差 4ms 就够让 `effective_from < created_at` 这种"不该发生"
        的断言偶发失败（M15 回归第 4 次就是它）—— 同一个时间语义只允许一个时钟。

        用 `clock_timestamp()` 而不是 `now()`：后者是**事务开始**时刻，同一个
        事务里连开两版会拿到同一个值，而 `ck_clauses_effective_window` 要求
        旧版的 `effective_to` **严格大于** 旧版的 `effective_from`。
        """
        return cast(datetime, await self.session.scalar(select(func.clock_timestamp())))

    # ------------------------------------------------------------------ 写

    async def next_version(self, clause_key: str) -> int:
        """这条 `clause_key` 下一个可用的版本号（没有历史就是 1）。"""
        latest = await self.session.scalar(
            select(ClauseRecord.version)
            .where(ClauseRecord.clause_key == clause_key)
            .order_by(ClauseRecord.version.desc())
            .limit(1)
        )
        return (latest or 0) + 1

    async def create_candidate(
        self,
        *,
        clause_key: str,
        source_quote: str,
        requirement: str,
        condition: dict[str, Any],
        required_roles: list[str] | None = None,
        exceptions: list[str] | None = None,
        evidence: list[str] | None = None,
        testable: bool = False,
        testable_reason: str | None = None,
        source_chunk_id: uuid.UUID | None = None,
        source_doc_id: uuid.UUID | None = None,
        source_doc_version: int | None = None,
    ) -> ClauseRecord:
        """落一条**未确认**的候选。

        `clause_key` 的形状由调用方先过 `domain.clause.clause_key_is_valid` ——
        仓库层不重复实现校验（两处校验迟早不一致，而这里的不一致会让
        "同一条规定几种写法并存"这件事悄悄发生）。
        """
        record = ClauseRecord(
            clause_key=clause_key,
            version=await self.next_version(clause_key),
            source_quote=source_quote,
            requirement=requirement,
            condition=dict(condition),
            required_roles=list(required_roles or []),
            exceptions=list(exceptions or []),
            evidence=list(evidence or []),
            testable=testable,
            testable_reason=testable_reason,
            source_chunk_id=source_chunk_id,
            source_doc_id=source_doc_id,
            source_doc_version=source_doc_version,
        )
        self.session.add(record)
        await self.session.flush()
        return record

    async def confirm(
        self,
        clause_id: uuid.UUID,
        *,
        confirmed_by: uuid.UUID,
        now: datetime | None = None,
        supersede_previous: bool = True,
    ) -> ClauseRecord:
        """人工确认这一版：结束上一版、把这一版的生效起点钉在确认时刻。

        三种拒绝都是**409**而不是 422：调用方给的东西本身没错，
        错的是"当前状态不允许这么做"（与全项目对冲突的口径一致）。
        """
        record = await self.get(clause_id)
        if record is None:
            raise NotFoundError(f"条款不存在：{clause_id}")
        if record.confirmed_at is not None:
            raise ConflictError(f"条款 {record.clause_key} 第 {record.version} 版已经确认过了")
        if record.effective_to is not None:
            raise ConflictError(
                f"条款 {record.clause_key} 第 {record.version} 版已经结束，不能再确认"
            )

        moment = now if now is not None else await self.db_clock()
        if supersede_previous:
            previous = await self._active_version(record.clause_key, exclude_id=record.id)
            if previous is not None:
                # 边界严丝合缝：旧版结束的时刻就是新版开始的时刻。
                # 但 `ck_clauses_effective_window` 要求**严格大于** —— 两次确认落
                # 在同一微秒时（时钟分辨率所限，实测偶发），直接写会得到
                # `effective_to == effective_from` 被数据库拒绝、表现为 500。
                # 往后推 1µs：新版晚一刻生效，仍没有任何一刻两版同时有效。
                if moment <= previous.effective_from:
                    moment = previous.effective_from + timedelta(microseconds=1)
                previous.effective_to = moment
                # ⚠️ **必须先 flush 再确认新版**（实测撞过 `uq_clauses_active_confirmed`）。
                # 不在这里断一下，两条 UPDATE 会进同一批，而 SQLAlchemy 的工作单元
                # 不保证"先结束旧的、再点亮新的"这个顺序 —— 只要新的那条先落库，
                # 部分唯一索引就当场看到**两条**同时生效的记录，抛 UniqueViolation。
                # 那个报错在应用层看起来像个数据库问题，实际是"顺序没控住"。
                await self.session.flush()

        record.effective_from = moment
        record.confirmed_at = moment
        record.confirmed_by = confirmed_by
        await self.session.flush()
        return record

    async def supersede(
        self,
        *,
        clause_key: str,
        effective_to: datetime | None = None,
    ) -> int:
        """把这条条款的生效版本结束掉（不换新版，直接作废）。

        单独留一个入口是因为"新版取代旧版"与"这条规定被废止"是两件事：
        前者走 `confirm(新版)`，后者走这里。混在一起会让"作废"必须造一个假新版。
        """
        previous = await self._active_version(clause_key)
        if previous is None:
            return 0
        previous.effective_to = effective_to or await self.db_clock()
        await self.session.flush()
        return 1

    # ------------------------------------------------------------------ 读

    async def get(self, clause_id: uuid.UUID) -> ClauseRecord | None:
        return await self.session.get(ClauseRecord, clause_id)

    async def list_active(self, *, now: datetime | None = None) -> list[ClauseRecord]:
        """**现在生效的、已确认的**条款。

        三个条件缺一不可，而且都不要漏：
          · `confirmed_at IS NOT NULL` —— 未经人确认的候选不参与核查；
          · `effective_from <= now`     —— 还没到生效时刻的版本不算；
          · `effective_to IS NULL OR > now` —— 已结束的旧版不算。
        """
        moment = now if now is not None else await self.db_clock()
        statement = (
            select(ClauseRecord)
            .where(
                ClauseRecord.confirmed_at.is_not(None),
                ClauseRecord.effective_from <= moment,
                or_(
                    ClauseRecord.effective_to.is_(None),
                    ClauseRecord.effective_to > moment,
                ),
            )
            .order_by(ClauseRecord.clause_key)
        )
        return list((await self.session.scalars(statement)).all())

    async def list_all(self, *, limit: int = 200) -> list[ClauseRecord]:
        """全部条款（含**未确认的候选**），新→旧。

        确认接口的列表要用它：待确认的候选恰恰是还没进 `list_active` 的那些，
        只看生效版本会让"抽取完了等人确认"这一步在界面上无从下手。
        """
        statement = (
            select(ClauseRecord)
            .order_by(ClauseRecord.created_at.desc(), ClauseRecord.clause_key)
            .limit(limit)
        )
        return list((await self.session.scalars(statement)).all())

    async def list_by_doc(self, doc_id: uuid.UUID) -> list[ClauseRecord]:
        """某份制度抽出来的全部条款（含未确认的候选）—— 供"抽取结果待审"页面用。"""
        statement = (
            select(ClauseRecord)
            .where(ClauseRecord.source_doc_id == doc_id)
            .order_by(ClauseRecord.clause_key, ClauseRecord.version)
        )
        return list((await self.session.scalars(statement)).all())

    async def list_for_anchors(
        self, pairs: Sequence[tuple[str, int]]
    ) -> list[ClauseRecord]:
        """按 `(clause_key, version)` 批量取历史条款；没有匹配就不返回替代版本。"""
        if not pairs:
            return []
        conditions = [
            and_(ClauseRecord.clause_key == key, ClauseRecord.version == version)
            for key, version in pairs
        ]
        statement = select(ClauseRecord).where(or_(*conditions))
        return list((await self.session.scalars(statement)).all())

    # ------------------------------------------------------------------ 领域映射

    @staticmethod
    def to_spec(record: ClauseRecord) -> ClauseSpec:
        """记录 → 领域对象。**纯映射，不做校验**。"""
        return ClauseSpec(
            clause_key=record.clause_key,
            version=int(record.version),
            required_roles=tuple(str(role) for role in (record.required_roles or [])),
            condition=dict(record.condition or {}),
            requirement=record.requirement,
            exceptions=tuple(str(item) for item in (record.exceptions or [])),
            evidence=tuple(str(item) for item in (record.evidence or [])),
            confirmed=record.confirmed_at is not None,
        )

    async def _active_version(
        self, clause_key: str, *, exclude_id: uuid.UUID | None = None
    ) -> ClauseRecord | None:
        """这条 `clause_key` 当前生效的已确认版本（至多一条，由部分唯一索引保证）。"""
        statement = select(ClauseRecord).where(
            ClauseRecord.clause_key == clause_key,
            ClauseRecord.confirmed_at.is_not(None),
            ClauseRecord.effective_to.is_(None),
        )
        if exclude_id is not None:
            statement = statement.where(ClauseRecord.id != exclude_id)
        return await self.session.scalar(statement.limit(1))
