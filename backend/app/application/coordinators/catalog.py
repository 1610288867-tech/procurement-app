"""采购目录与主数据用例（M1 供应商 → M2 部门 / 品类 / 预算）。

它是后面所有用例的模板：协调者拿端口 → 调数据 → **在这里 commit** → 返回。

唯一的例外是"业务判断"：审批策略的语义校验交给 `domain/rules.py`，
这一层只负责**调用**它并把结果转成错误，不自己写规则。
"""

import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from app.application.coordinators.approval import resolve_clause_history
from app.application.coordinators.audit import AuditTrail
from app.application.ports import (
    BudgetLedgerPort,
    BudgetTransactionView,
    BudgetView,
    CatalogRepositoryPort,
    CategoryView,
    DepartmentView,
    SupplierView,
    UnitOfWork,
)
from app.domain.approval_engine import check_reachability
from app.domain.budget_policy import BudgetError, check_total_adjustable
from app.domain.clause import clause_key_is_valid
from app.domain.enums import URGENCY_URGENT
from app.domain.policy_simulation import PolicySimulationResult, simulate_policy_change
from app.domain.rules import validate_policy
from app.errors import BusinessError, ConflictError, NotFoundError


class CatalogCoordinator:
    def __init__(
        self,
        *,
        catalog: CatalogRepositoryPort,
        uow: UnitOfWork,
        ledger: BudgetLedgerPort | None = None,
        audit: AuditTrail | None = None,
        clauses: Any | None = None,
    ) -> None:
        self._catalog = catalog
        self._uow = uow
        # 预算账本（M7）。看板要按"部门 × 品类"直接读预算与流水，
        # 那是钱的数据，纪律与"管理员维护主数据"不同（见 ports.BudgetLedgerPort）。
        self._ledger = ledger
        # 审计（批次 A2）：**可选**。只有管理员边界会注入；MCP、内部调用不写审计。
        # 注入后每个写方法在 commit 前落一行，写失败则整个事务回滚。
        self._audit = audit
        # 条款仓库（2026-12-21）：策略**保存时**跑与提交同一份条款解析。
        # 不注入时跳过该检查（部分测试装配），生产边界始终注入。
        self._clauses = clauses

    async def _assert_policy_saveable(self, approval_policy: Mapping[str, Any]) -> None:
        """策略语义校验 + 条款锚点解析（保存时）。

        条款解析与提交建链是**同一份实现**（`approval.resolve_clause_history`）：
        声明了版本就要求该版本存在（锚定历史版本合法），没声明就要求有现行生效版。
        不在保存时拦的话，坏策略能存进库，该品类之后**每一次提交**都 422 ——
        管理员只会看到"提交失败"，找不到根因。
        提交时的解析仍然保留：保存后条款可能被废止，策略也可能绕过接口直接改库。
        """
        _assert_policy_valid(approval_policy)
        await resolve_clause_history(self._clauses, approval_policy)

    async def _record_audit(
        self,
        *,
        action: str,
        target_type: str,
        target_id: str | None,
        before: Mapping[str, Any] | None,
        after: Mapping[str, Any] | None,
    ) -> None:
        if self._audit is None:
            return
        await self._audit.record(
            action=action,
            target_type=target_type,
            target_id=target_id,
            before=before,
            after=after,
        )

    # ------------------------------------------------------------------ 供应商

    async def list_suppliers(
        self, *, only_active: bool = True, only_qualified: bool = True
    ) -> Sequence[SupplierView]:
        """`only_qualified=False` 只有管理员列表会用（要能看到已过期/已停用的）。

        业务上的选人只能拿到 `only_qualified=True` 的结果 —— 资质过期即不可选。
        """
        return await self._catalog.list_suppliers(
            only_active=only_active, only_qualified=only_qualified
        )

    async def create_supplier(
        self,
        *,
        name: str,
        code: str,
        qualification_expires_at: datetime | None = None,
    ) -> SupplierView:
        record = await self._catalog.create_supplier(
            name=name, code=code, qualification_expires_at=qualification_expires_at
        )
        await self._record_audit(
            action="SUPPLIER_CREATE",
            target_type="supplier",
            target_id=str(record.id),
            before=None,
            after=_supplier_snapshot(record),
        )
        await self._uow.commit()
        return record

    async def disable_supplier(self, *, supplier_id: uuid.UUID, reason: str) -> None:
        before = await self._catalog.get_supplier(supplier_id)
        before_snapshot = _supplier_snapshot(before) if before is not None else None
        disabled = await self._catalog.disable_supplier(
            supplier_id=supplier_id, reason=reason
        )
        if not disabled:
            # 条件更新没命中 = 要么不存在，要么已经停用
            raise NotFoundError("供应商不存在，或已经停用")
        after = dict(before_snapshot) if before_snapshot is not None else None
        if after is not None:
            after["active"] = False
            after["disabled_reason"] = reason
        await self._record_audit(
            action="SUPPLIER_DISABLE",
            target_type="supplier",
            target_id=str(supplier_id),
            before=before_snapshot,
            after=after,
        )
        await self._uow.commit()

    # -------------------------------------------------------------------- 部门

    async def list_departments(
        self, *, only_active: bool = True, limit: int | None = None
    ) -> Sequence[DepartmentView]:
        return await self._catalog.list_departments(only_active=only_active, limit=limit)

    async def create_department(
        self, *, name: str, code: str, parent_id: uuid.UUID | None = None
    ) -> DepartmentView:
        record = await self._catalog.create_department(
            name=name, code=code, parent_id=parent_id
        )
        await self._record_audit(
            action="DEPARTMENT_CREATE",
            target_type="department",
            target_id=str(record.id),
            before=None,
            after=_department_snapshot(record),
        )
        await self._uow.commit()
        return record

    async def require_department(self, department_id: uuid.UUID) -> DepartmentView:
        """部门必须存在（M16 / 16.1 建号时用）。

        不存在的部门如果不在这里拦住，建号会撞外键违约 → 500，
        而它其实是一个"输入写错了"的 422。
        """
        department = await self._catalog.get_department(department_id)
        if department is None:
            raise BusinessError(
                f"部门不存在：{department_id}", status_code=422, code="INVALID_DEPARTMENT"
            )
        return department

    # ---------------------------------------------------------------- 采购品类

    async def list_categories(self, *, only_active: bool = True) -> Sequence[CategoryView]:
        return await self._catalog.list_categories(only_active=only_active)

    async def get_category(self, category_id: uuid.UUID) -> CategoryView:
        record = await self._catalog.get_category(category_id)
        if record is None:
            raise NotFoundError(f"品类不存在：{category_id}")
        return record

    async def create_category(
        self,
        *,
        name: str,
        code: str,
        form_schema: Mapping[str, Any],
        approval_policy: Mapping[str, Any],
    ) -> CategoryView:
        await self._assert_policy_saveable(approval_policy)
        record = await self._catalog.create_category(
            name=name,
            code=code,
            form_schema=form_schema,
            approval_policy=approval_policy,
        )
        await self._record_audit(
            action="CATEGORY_CREATE",
            target_type="category",
            target_id=str(record.id),
            before=None,
            after=_category_snapshot(record),
        )
        await self._uow.commit()
        return record

    async def update_approval_policy(
        self,
        *,
        category_id: uuid.UUID,
        approval_policy: Mapping[str, Any],
        expected_version: int,
    ) -> CategoryView:
        await self._assert_policy_saveable(approval_policy)
        before = await self._catalog.get_category(category_id)
        # ⚠️ **先快照再更新**：`get_category` 与 `update_approval_policy` 拿到的
        # 很可能是同一个身份映射对象；更新会就地改它，晚一步快照就得到"改后值"。
        before_snapshot = _category_snapshot(before) if before is not None else None
        record = await self._catalog.update_approval_policy(
            category_id=category_id,
            approval_policy=approval_policy,
            expected_version=expected_version,
        )
        if record is None:
            current = await self._catalog.get_category(category_id)
            if current is None:
                raise NotFoundError(f"品类不存在：{category_id}")
            if current.version != expected_version:
                raise ConflictError(
                    f"审批策略已被他人发布（当前版本 {current.version}，"
                    f"你提交的是 {expected_version}），请刷新后再改"
                )
            raise ConflictError("审批策略发布失败，请刷新后重试")

        await self._record_audit(
            action="CATEGORY_POLICY_UPDATE",
            target_type="category",
            target_id=str(category_id),
            before=before_snapshot,
            after=_category_snapshot(record),
        )
        await self._uow.commit()
        return record

    async def simulate_approval_policy(
        self,
        *,
        category_id: uuid.UUID,
        candidate_policy: Mapping[str, Any],
    ) -> PolicySimulationResult:
        """只读模拟候选策略；现行策略永远从当前数据库状态读取。"""
        current = await self._catalog.get_category(category_id)
        if current is None:
            raise NotFoundError(f"品类不存在：{category_id}")
        return simulate_policy_change(current.approval_policy, candidate_policy)

    # -------------------------------------------------------------------- 预算

    async def list_budgets(
        self, *, department_id: uuid.UUID | None = None, year: int | None = None
    ) -> Sequence[BudgetView]:
        return await self._catalog.list_budgets(department_id=department_id, year=year)

    async def create_budget(
        self, *, department_id: uuid.UUID, category_id: uuid.UUID, year: int, amount_fen: int
    ) -> BudgetView:
        record = await self._catalog.create_budget(
            department_id=department_id,
            category_id=category_id,
            year=year,
            amount_fen=amount_fen,
        )
        await self._record_audit(
            action="BUDGET_CREATE",
            target_type="budget",
            target_id=str(record.id),
            before=None,
            after=_budget_snapshot(record),
        )
        await self._uow.commit()
        return record

    async def update_budget_total(
        self, *, budget_id: uuid.UUID, amount_fen: int, expected_version: int
    ) -> BudgetView:
        """改预算总额（管理员）。**只改总额**：部门 × 年度 × 品类是这条预算的身份。

        条件更新一次判三件事：存在性、版本、以及"不低于已预留 + 已花"。
        失败后**再读一行**才翻译成 404 / 409 / 422 —— 让判定只有一处。
        """
        before = await self._catalog.get_budget(budget_id)
        # 同 `update_approval_policy`：先快照，避免身份映射被更新后就地改掉旧值。
        before_snapshot = _budget_snapshot(before) if before is not None else None
        record = await self._catalog.update_budget_total(
            budget_id=budget_id,
            amount_fen=amount_fen,
            expected_version=expected_version,
        )
        if record is not None:
            await self._record_audit(
                action="BUDGET_UPDATE",
                target_type="budget",
                target_id=str(budget_id),
                before=before_snapshot,
                after=_budget_snapshot(record),
            )
            await self._uow.commit()
            return record

        current = await self._catalog.get_budget(budget_id)
        if current is None:
            raise NotFoundError(f"预算不存在：{budget_id}")
        if current.version != expected_version:
            raise ConflictError(
                f"预算已被他人修改（当前版本 {current.version}，"
                f"你提交的是 {expected_version}），请刷新后再改"
            )
        try:
            check_total_adjustable(
                amount_reserved=current.amount_reserved,
                amount_spent=current.amount_spent,
                new_total=amount_fen,
            )
        except BudgetError as exc:
            raise BusinessError(
                str(exc), status_code=422, code="BUDGET_TOTAL_BELOW_USED"
            ) from exc
        # 三个条件逐一排除后仍失败：并发下有人刚改过，交给调用方重试。
        raise ConflictError("预算更新失败，请刷新后重试")

    # ------------------------------------------------------- 预算看板（M7，只读）

    async def list_all_budgets(
        self, *, year: int | None = None
    ) -> Sequence[tuple[BudgetView, str, str]]:
        """全部预算（财务 / 管理员看板用），带部门名与品类名。

        **只读**：看板不提供任何写入口 —— 改预算仍然只走 `/admin/budgets`。
        这样"谁能改钱"与"谁能看钱"是两个可以分别收紧的口径。
        """
        if self._ledger is None:  # pragma: no cover - 边界层总是会注入
            raise BusinessError("预算账本未装配", status_code=500)
        return await self._ledger.list_budgets(year=year)

    async def list_budget_transactions(
        self, *, budget_id: uuid.UUID | None = None, limit: int = 50
    ) -> Sequence[tuple[BudgetTransactionView, str]]:
        """最近的预算流水（新→旧），带申请单号。"""
        if self._ledger is None:  # pragma: no cover
            raise BusinessError("预算账本未装配", status_code=500)
        return await self._ledger.list_transactions(budget_id=budget_id, limit=limit)


def _assert_policy_valid(policy: Mapping[str, Any]) -> None:
    """三层校验的第二层（语义）+ 第三层（可达性）。

    结构（Pydantic）第一层在边界层。这一层不过 = 直接 422，且把具体问题原样写给管理员。

    - 第二层 `validate_policy`：路径白名单 / 整数分 / 零阈值兜底 / order 不重复 ——
      拦的是"规则本身写错"；
    - 第三层 `check_reachability`（M6 补上）：拿几个代表性金额反推 ——
      拦的是"规则写得没错、但永远不会生效"，例如某一级的阈值高到任何金额都够不着。
      这类问题**不会报错、只会静默降低审批层级**，所以必须在这里拦住。
    """
    problems = validate_policy(policy)
    # 加急件那一级只在 urgency=URGENT 时生效，探测时要带上它，否则会被误判成死步骤
    problems += check_reachability(policy, urgency=URGENCY_URGENT)
    problems += _clause_key_problems(policy)
    if problems:
        raise BusinessError(
            "审批策略不合法：" + "；".join(problems),
            status_code=422,
            code="INVALID_APPROVAL_POLICY",
        )


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _supplier_snapshot(record: Any) -> dict[str, Any]:
    """审计用白名单。**不放任何无关字段**：审计不是数据库转储。"""
    return {
        "id": str(record.id),
        "code": record.code,
        "name": record.name,
        "active": bool(record.active),
        "qualification_expires_at": _iso(record.qualification_expires_at),
    }


def _department_snapshot(record: Any) -> dict[str, Any]:
    return {
        "id": str(record.id),
        "code": record.code,
        "name": record.name,
        "parent_id": str(record.parent_id) if record.parent_id else None,
        "active": bool(record.active),
    }


def _category_snapshot(record: Any) -> dict[str, Any]:
    """审批策略也进审计 —— 它决定"谁审批"，比改一条数据更危险。

    `form_schema` 可能很大且与审批链无关，这里刻意只留它的键名，不留整份 schema。
    """
    return {
        "id": str(record.id),
        "code": record.code,
        "name": record.name,
        "version": int(record.version),
        "active": bool(record.active),
        "approval_policy": record.approval_policy,
        "form_schema_keys": sorted((record.form_schema or {}).keys()),
    }


def _budget_snapshot(record: Any) -> dict[str, Any]:
    return {
        "id": str(record.id),
        "department_id": str(record.department_id),
        "category_id": str(record.category_id),
        "year": int(record.year),
        "amount_total_fen": int(record.amount_total),
        "amount_reserved_fen": int(record.amount_reserved),
        "amount_spent_fen": int(record.amount_spent),
        "version": int(record.version),
    }


def _clause_key_problems(policy: Mapping[str, Any]) -> list[str]:
    """校验策略步骤上可选的 `clause_key`（M15.3）。

    为什么放在这一层而不是 `domain/rules.py`：形状规则唯一的权威是
    `domain/clause.py:clause_key_is_valid`，而 `domain/clause.py` 为了 `check_clause`
    已经 import 了 `domain/approval_engine.py`；让 `rules` 反向 import `clause` 会成环。
    放在应用层的协调者里既避开了环，又和"保存策略时校验"这个时机对齐。

    **只校验出现了的**：没写 `clause_key` 的步骤是合法的（大量历史策略如此）。
    写了但形状不对要拦 —— 一个写错的锚点不会让任何计算报错，
    只会让偏差报告把它算成另一条规定（`_CLAUSE_KEY_RE` 的注释里写过这个代价）。
    """
    steps: list[Any] = []
    raw_steps = policy.get("steps")
    if isinstance(raw_steps, (list, tuple)):
        steps.extend(raw_steps)
    urgency = policy.get("urgency_extra_step")
    if isinstance(urgency, Mapping):
        steps.append(urgency)

    problems: list[str] = []
    for step in steps:
        if not isinstance(step, Mapping):
            continue
        key = step.get("clause_key")
        if key is None:
            continue
        if not clause_key_is_valid(key):
            problems.append(
                f"步骤 order={step.get('order')} 的 clause_key 形状不合法：{key!r}"
                "（要求大写字母数字分段、用 - 连接，如 EMERGENCY-PURCHASE-3.2）"
            )
    return problems
