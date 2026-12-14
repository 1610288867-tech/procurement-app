"""主数据（部门 / 品类 / 供应商 / 预算）的数据访问。

纪律：**只 flush()，不 commit()** —— 事务边界在 `application/coordinators/`。
数据库层的冲突（重码、重复预算、外键不存在）在这里翻译成业务错误，
让调用方拿到的是「哪里错了」，而不是一个 SQL 报错。
"""

import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import BusinessError, ConflictError
from app.infrastructure.records.catalog import (
    BudgetRecord,
    DepartmentRecord,
    PurchaseCategoryRecord,
    SupplierRecord,
)

#: 主数据整表下拉的防失控上限；超过说明需要清理或改为筛选接口，不是继续放大下拉。
MAX_MASTER_DATA_ROWS = 500


class CatalogRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # ------------------------------------------------------------------ 供应商

    async def list_suppliers(
        self,
        *,
        only_active: bool = True,
        only_qualified: bool = True,
        limit: int = MAX_MASTER_DATA_ROWS,
    ) -> list[SupplierRecord]:
        """供应商列表。

        `only_qualified` 实现业务规则第 4 条「资质过期即不可选」：
        **用查询时过滤实现，不用定时任务** —— 定时任务会出现状态漂移
        （任务没跑成，过期供应商就还挂在可选列表里）。

        `qualification_expires_at` 为空的视为**长期有效**，不参与过滤。
        """
        statement = select(SupplierRecord).order_by(SupplierRecord.name, SupplierRecord.id)
        if only_active:
            statement = statement.where(SupplierRecord.active.is_(True))
        if only_qualified:
            statement = statement.where(
                or_(
                    SupplierRecord.qualification_expires_at.is_(None),
                    SupplierRecord.qualification_expires_at > func.now(),
                )
            )
        return list((await self.session.scalars(statement)).all())

    async def get_supplier(self, supplier_id: uuid.UUID) -> SupplierRecord | None:
        return await self.session.get(SupplierRecord, supplier_id)

    async def create_supplier(
        self,
        *,
        name: str,
        code: str,
        qualification_expires_at: datetime | None = None,
    ) -> SupplierRecord:
        """冲突交给数据库唯一约束判定，不做"先查再插"。"""
        record = SupplierRecord(
            name=name, code=code, qualification_expires_at=qualification_expires_at
        )
        self.session.add(record)
        try:
            await self.session.flush()
        except IntegrityError as exc:
            raise ConflictError(f"供应商编码已存在：{code}") from exc
        return record

    async def disable_supplier(self, *, supplier_id: uuid.UUID, reason: str) -> bool:
        """条件更新：已经停用的再停一次返回 False，不重复写。

        用 RETURNING 而不是 rowcount —— 异步 Result 的类型标注里没有 rowcount，
        而 RETURNING 既能判断命中、又是强类型的（M6 的预算预留会沿用这个写法）。
        """
        statement = (
            update(SupplierRecord)
            .where(SupplierRecord.id == supplier_id, SupplierRecord.active.is_(True))
            .values(active=False, disabled_reason=reason)
            .returning(SupplierRecord.id)
            .execution_options(synchronize_session=False)
        )
        result = await self.session.execute(statement)
        return result.scalar_one_or_none() is not None

    # -------------------------------------------------------------------- 部门

    async def list_departments(
        self, *, only_active: bool = True, limit: int | None = None
    ) -> list[DepartmentRecord]:
        statement = select(DepartmentRecord).order_by(DepartmentRecord.code, DepartmentRecord.id)
        if only_active:
            statement = statement.where(DepartmentRecord.active.is_(True))
        if limit is not None:
            statement = statement.limit(limit)
        return list((await self.session.scalars(statement)).all())

    async def get_department(self, department_id: uuid.UUID) -> DepartmentRecord | None:
        return await self.session.get(DepartmentRecord, department_id)

    async def create_department(
        self, *, name: str, code: str, parent_id: uuid.UUID | None = None
    ) -> DepartmentRecord:
        if parent_id is not None and await self.get_department(parent_id) is None:
            raise BusinessError(
                f"上级部门不存在：{parent_id}",
                status_code=422,
                code="DEPARTMENT_NOT_FOUND",
            )
        record = DepartmentRecord(name=name, code=code, parent_id=parent_id)
        self.session.add(record)
        try:
            await self.session.flush()
        except IntegrityError as exc:
            raise ConflictError(f"部门编码已存在：{code}") from exc
        return record

    # ---------------------------------------------------------------- 采购品类

    async def list_categories(
        self, *, only_active: bool = True, limit: int = MAX_MASTER_DATA_ROWS
    ) -> list[PurchaseCategoryRecord]:
        # 品类窗口按创建时间倒序：有界下拉必须先看到新建品类，否则在数据
        # 未清理前会被 500 条旧测试数据挤掉；展示层仍可自行按名称过滤。
        statement = select(PurchaseCategoryRecord).order_by(
            PurchaseCategoryRecord.created_at.desc(),
            PurchaseCategoryRecord.name,
            PurchaseCategoryRecord.id,
        )
        if only_active:
            statement = statement.where(PurchaseCategoryRecord.active.is_(True))
        statement = statement.limit(limit)
        return list((await self.session.scalars(statement)).all())

    async def get_category(self, category_id: uuid.UUID) -> PurchaseCategoryRecord | None:
        return await self.session.get(PurchaseCategoryRecord, category_id)

    async def create_category(
        self,
        *,
        name: str,
        code: str,
        form_schema: Mapping[str, Any],
        approval_policy: Mapping[str, Any],
    ) -> PurchaseCategoryRecord:
        record = PurchaseCategoryRecord(
            name=name,
            code=code,
            form_schema=dict(form_schema),
            approval_policy=dict(approval_policy),
        )
        self.session.add(record)
        try:
            await self.session.flush()
        except IntegrityError as exc:
            raise ConflictError(f"品类编码已存在：{code}") from exc
        return record

    async def update_approval_policy(
        self,
        *,
        category_id: uuid.UUID,
        approval_policy: Mapping[str, Any],
        expected_version: int,
    ) -> PurchaseCategoryRecord | None:
        """改审批策略：`id + expected_version` 都写进 `WHERE`，版本号 +1。

        和预算更新一样，条件更新返回 None 时不在仓库层猜原因；协调者重读
        当前行后再翻译成 404 / 409，保证并发判定只有一处。
        """
        statement = (
            update(PurchaseCategoryRecord)
            .where(
                PurchaseCategoryRecord.id == category_id,
                PurchaseCategoryRecord.version == expected_version,
            )
            .values(
                approval_policy=dict(approval_policy),
                version=PurchaseCategoryRecord.version + 1,
            )
            .returning(PurchaseCategoryRecord.id)
        )
        updated = (await self.session.execute(statement)).scalar_one_or_none()
        if updated is None:
            return None
        await self.session.flush()
        reread_statement = (
            select(PurchaseCategoryRecord)
            .where(PurchaseCategoryRecord.id == category_id)
            .execution_options(populate_existing=True)
        )
        return (await self.session.scalars(reread_statement)).one_or_none()

    # -------------------------------------------------------------------- 预算

    async def list_budgets(
        self,
        *,
        department_id: uuid.UUID | None = None,
        year: int | None = None,
        limit: int = MAX_MASTER_DATA_ROWS,
    ) -> list[BudgetRecord]:
        # 排序必须「新年度在前 + 新建在前」：管理员第一页要立刻看到刚建的预算。
        # 2026-12-03 回归第 10 步根因：旧排序 year,id 的 id 是随机 uuid，同年度内
        # 顺序等价于随机——202 条预算分 21 页，新行几乎永远进不了第一页，
        # 浏览器自检 C3 等不到新行（此前能过只是第一页恰好有别的 ¥1,000.00 行）。
        # created_at 并列时用 id 兜底；看板（budget_repo）同语义：新年度在前。
        statement = select(BudgetRecord).order_by(
            BudgetRecord.year.desc(),
            BudgetRecord.created_at.desc(),
            BudgetRecord.id.desc(),
        )
        if department_id is not None:
            statement = statement.where(BudgetRecord.department_id == department_id)
        if year is not None:
            statement = statement.where(BudgetRecord.year == year)
        statement = statement.limit(limit)
        return list((await self.session.scalars(statement)).all())

    async def create_budget(
        self, *, department_id: uuid.UUID, category_id: uuid.UUID, year: int, amount_fen: int
    ) -> BudgetRecord:
        # 先给出「哪个引用不存在」这种可自救的提示；剩下的冲突交给唯一约束
        if await self.get_department(department_id) is None:
            raise BusinessError(
                f"部门不存在：{department_id}", status_code=422, code="DEPARTMENT_NOT_FOUND"
            )
        if await self.get_category(category_id) is None:
            raise BusinessError(
                f"品类不存在：{category_id}", status_code=422, code="CATEGORY_NOT_FOUND"
            )

        record = BudgetRecord(
            department_id=department_id,
            category_id=category_id,
            year=year,
            amount_total=amount_fen,
        )
        self.session.add(record)
        try:
            await self.session.flush()
        except IntegrityError as exc:
            raise ConflictError("该部门 + 年度 + 品类的预算已存在") from exc
        return record

    async def get_budget(self, budget_id: uuid.UUID) -> BudgetRecord | None:
        """按 id 读预算，**强制从库里取**（条件更新失败后要用它解释原因）。

        `populate_existing=True` 是必须的：身份映射里可能还留着更新前的旧版本，
        读到旧版本会把"版本冲突"误判成"没找到"，错误码就从 409 退化成 404。
        """
        statement = (
            select(BudgetRecord)
            .where(BudgetRecord.id == budget_id)
            .execution_options(populate_existing=True)
        )
        return (await self.session.scalars(statement)).one_or_none()

    async def update_budget_total(
        self, *, budget_id: uuid.UUID, amount_fen: int, expected_version: int
    ) -> BudgetRecord | None:
        """改总额，**三个条件全部写进 `WHERE`**：

        `id` + `version`（乐观锁）+ `新总额 >= 已预留 + 已花`（不变量）。

        返回 `None` = 至少一个条件没满足。**不在这里猜是哪一个** ——
        用例层重新读一行之后再翻译成 404 / 409 / 422，判定只有一处。
        """
        statement = (
            update(BudgetRecord)
            .where(
                BudgetRecord.id == budget_id,
                BudgetRecord.version == expected_version,
                amount_fen >= BudgetRecord.amount_reserved + BudgetRecord.amount_spent,
            )
            .values(amount_total=amount_fen, version=BudgetRecord.version + 1)
            .returning(BudgetRecord.id)
        )
        updated = (await self.session.execute(statement)).scalar_one_or_none()
        if updated is None:
            return None
        await self.session.flush()
        return await self.get_budget(budget_id)
