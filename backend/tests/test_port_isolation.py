"""端口隔离证据（2026-12-03 阶段二 第 2 步审计）。

审计结论：`application/ports.py` 的 84 个端口方法全部以 Protocol/View 声明，
签名里零 ORM Record、零 Session（分类：**已隔离，保持不变**；不用把 Record
机械复制成另一套 DTO）。本文件补两条行为证据，防未来退化：

1. Session 关闭后，创建/列表两条路径的端口返回值读取全部协议字段，
   **语句数为 0**（依赖 `expire_on_commit=False` + 查询即加载；
   若有人把关系属性或懒加载对象混进 View 面，这里会立刻红或报 DetachedInstanceError）。
2. 查询数不随明细增长已有证据：test_query_plans.py
   （申请详情语句数持平断言），此处不重复。
"""
from __future__ import annotations

import pytest
from sqlalchemy import event, text

from app.database import SessionFactory, engine
from app.infrastructure.repositories.catalog_repo import CatalogRepository

pytestmark = pytest.mark.integration

BUDGET_FIELDS = (
    "id",
    "department_id",
    "category_id",
    "year",
    "amount_total",
    "amount_reserved",
    "amount_spent",
    "version",
)
CATEGORY_FIELDS = ("id", "name", "code", "form_schema", "approval_policy", "version", "active")
DEPARTMENT_FIELDS = ("id", "name", "code", "parent_id", "active")


async def _cleanup(code_prefix: str) -> None:
    async with SessionFactory() as session:
        await session.execute(
            text("DELETE FROM budgets WHERE category_id IN (SELECT id FROM purchase_categories WHERE code LIKE :p)"),
            {"p": code_prefix + "%"},
        )
        await session.execute(
            text("DELETE FROM purchase_categories WHERE code LIKE :p"),
            {"p": code_prefix + "%"},
        )
        await session.execute(
            text("DELETE FROM departments WHERE code LIKE :p"),
            {"p": code_prefix + "%"},
        )
        await session.commit()


async def test_created_views_readable_after_session_close_without_io() -> None:
    """写路径：create_* 的返回值在 Session 关闭后读全部协议字段，零语句。"""
    await _cleanup("PORT-ISO-%")
    async with SessionFactory() as session:
        repo = CatalogRepository(session)
        dept = await repo.create_department(name="端口隔离部门", code="PORT-ISO-DEPT")
        cat = await repo.create_category(
            name="端口隔离品类",
            code="PORT-ISO-CAT",
            form_schema={},
            approval_policy={"steps": [{"order": 10, "role": "DEPT_MANAGER", "when": {"gte": ["amount_fen", 0]}}]},
        )
        budget = await repo.create_budget(
            department_id=dept.id,
            category_id=cat.id,
            year=2026,
            amount_fen=250_000,
        )
        await session.commit()
    # ---- Session 已关闭：以下读取必须全部命中已加载值，一条语句都不能发 ----
    counter = {"n": 0}

    def _bump(*args, **kwargs) -> None:
        counter["n"] += 1

    event.listen(engine.sync_engine, "before_cursor_execute", _bump)
    try:
        for field in DEPARTMENT_FIELDS:
            getattr(dept, field)
        for field in CATEGORY_FIELDS:
            getattr(cat, field)
        for field in BUDGET_FIELDS:
            getattr(budget, field)
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", _bump)
    assert counter["n"] == 0, f"detached 读触发了 {counter[chr(110)]} 条语句——View 面混入了懒加载对象"
    await _cleanup("PORT-ISO-%")


async def test_listed_views_readable_after_session_close_without_io() -> None:
    """读路径：list_budgets 的返回值在 Session 关闭后逐行读协议字段，零语句。"""
    await _cleanup("PORT-ISO-%")
    async with SessionFactory() as session:
        repo = CatalogRepository(session)
        dept = await repo.create_department(name="端口隔离部门二", code="PORT-ISO-DEPT2")
        cat = await repo.create_category(
            name="端口隔离品类二",
            code="PORT-ISO-CAT2",
            form_schema={},
            approval_policy={"steps": []},
        )
        await repo.create_budget(
            department_id=dept.id,
            category_id=cat.id,
            year=2026,
            amount_fen=300_000,
        )
        await session.commit()

    async with SessionFactory() as session:
        listed = await CatalogRepository(session).list_budgets()
    # ---- Session 已关闭 ----
    counter = {"n": 0}

    def _bump(*args, **kwargs) -> None:
        counter["n"] += 1

    event.listen(engine.sync_engine, "before_cursor_execute", _bump)
    try:
        mine = [row for row in listed if str(row.id) and row.category_id == cat.id]
        assert mine, "列表里找不到刚建的预算"
        for row in mine:
            for field in BUDGET_FIELDS:
                getattr(row, field)
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", _bump)
    assert counter["n"] == 0, f"detached 列表读触发了 {counter[chr(110)]} 条语句"
    await _cleanup("PORT-ISO-%")
