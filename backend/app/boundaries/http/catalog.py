"""主数据接口：部门 / 品类 / 供应商 / 预算。

边界层只做三件事：校验输入、装配依赖、把记录转成响应模型。
业务规则在 `domain/`，事务边界在 `application/`。

============================ 2026-10-03：供应商列表收口 ============================
原先 `/api/v1/suppliers` 是**完全公开**的，而且带一个**客户端可控**的 `only_active` 参数
（传 `false` 就能索取已停用的供应商）。这违反两条：

  - 内控指引第 7 条把**合格供应商清单**划给采购/管理职能（"授予相应的请购权"是前提）；
  - OWASP 的最小权限与"默认拒绝"：最窄的角色不该拿到"要不要过滤"的开关。

所以两处一起改：**该接口改为要求登录**，`only_active` **从客户端参数收掉**
（合格过滤写死；要看全部请走 `/api/v1/admin/suppliers`，那里本来就要求 ADMIN）。
"""

import uuid
from datetime import date, datetime
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.coordinators.audit import AuditTrail
from app.application.coordinators.catalog import CatalogCoordinator
from app.application.coordinators.supplier_performance import (
    supplier_performance_coordinator,
)
from app.boundaries.deps import CurrentUser, require_roles
from app.database import get_session
from app.domain.permissions import ROLE_ADMIN, ROLE_FINANCE, ROLE_PROCUREMENT
from app.infrastructure.repositories.budget_repo import BudgetRepository
from app.infrastructure.repositories.catalog_repo import (
    MAX_MASTER_DATA_ROWS,
    CatalogRepository,
)
from app.infrastructure.repositories.clause_repo import ClauseRepository

router = APIRouter(tags=["主数据"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def catalog_coordinator(
    session: AsyncSession, *, audit: AuditTrail | None = None
) -> CatalogCoordinator:
    """装配依赖。仓库与会话在结构上满足 application/ports.py 里的协议。

    `audit` 只有管理员写接口会传：MCP / AI 工具读主数据时不写审计。
    """
    return CatalogCoordinator(
        catalog=CatalogRepository(session),
        uow=session,
        ledger=BudgetRepository(session),
        audit=audit,
        clauses=ClauseRepository(session),
    )


# ---------------------------------------------------------------- 响应模型


class SupplierOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    code: str
    active: bool
    qualification_expires_at: datetime | None = None


class PerformanceOrderOut(BaseModel):
    order_no: str
    request_id: uuid.UUID
    amount_fen: int
    ordered_at: datetime
    promised_on: date | None
    received_at: datetime | None
    delivery_days: float | None


class DeliveryOut(BaseModel):
    """交付一组数。`avg_days` / `p90_days` 为 `None` 表示"还没有已收货的订单"。"""

    order_count: int
    delivered_count: int
    avg_days: float | None
    p90_days: float | None
    undelivered_alert_count: int


class SupplierPerformanceOut(BaseModel):
    supplier_id: uuid.UUID
    supplier_name: str
    supplier_code: str
    active: bool
    delivery: DeliveryOut
    on_time_delivery_rate: float | None
    promised_delivered_count: int
    promised_overdue_open_count: int
    acceptance_rate: float | None
    accepted_quantity: int
    ordered_quantity: int
    price_deviation: float | None
    peer_quote_count: int
    qualification_expires_at: datetime | None
    qualification_state: str
    days_until_expiry: int | None
    orders: list[PerformanceOrderOut]


class DepartmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    code: str
    parent_id: uuid.UUID | None
    active: bool


class ApprovalStepOut(BaseModel):
    """审批链一级的结构化输出。2026-12-03 契约收紧前是裸 dict，
    前端拿到只能当 unknown 处理。字段与 ApprovalStepIn 对齐
    （Out 更严：mode / order 必填——存量策略都满足）。"""

    order: int
    role: Literal["DEPT_MANAGER", "DEPT_HEAD", "PROCUREMENT", "FINANCE", "GM"]
    mode: Literal["SINGLE", "ALL"]
    when: dict = Field(default_factory=dict)
    clause_key: str | None = None


class ApprovalPolicyOut(BaseModel):
    """extra=allow：存量策略里的未知键原样透传，响应字节不因收紧而漂移。"""

    model_config = ConfigDict(extra="allow")

    steps: list[ApprovalStepOut] = Field(default_factory=list)
    skip_when_framework_contract: bool | None = None
    urgency_extra_step: ApprovalStepOut | None = None


class CategoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    code: str
    form_schema: dict
    approval_policy: ApprovalPolicyOut
    version: int
    active: bool


class BudgetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    department_id: uuid.UUID
    category_id: uuid.UUID
    year: int
    # 金额一律整数「分」，字段名带 _fen 提醒调用方
    amount_total_fen: int = Field(validation_alias="amount_total")
    amount_reserved_fen: int = Field(validation_alias="amount_reserved")
    amount_spent_fen: int = Field(validation_alias="amount_spent")
    #: 乐观锁版本：界面上改总额时原样回传，不一致会得到 409。
    #: 必填（无默认值）：model_validate 从库里取，恒有值——
    #: 契约里它必须是 required，前端乐观锁才不用处理 undefined。
    version: int


# -------------------------------------------------------------------- 供应商


@router.get("/api/v1/suppliers", response_model=list[SupplierOut], summary="列出合格供应商")
async def list_suppliers(
    user: CurrentUser, session: SessionDep
) -> list[SupplierOut]:
    """只返回**合格**供应商：未停用、且资质未过期（业务规则第 4 条）。

    过期的按查询时过滤挡在外面，不用定时任务 —— 定时任务没跑成，
    过期供应商就会一直挂在可选列表里。

    **过滤条件是写死的，不接受客户端传参**（`only_active` 已于 2026-10-03 收掉）：
    否则一个最窄的角色只要加 `?only_active=false` 就能拿到已停用的供应商，
    而"合格供应商清单"本身是采购/管理职能的资产（内控指引第 7 条）。
    需要看全部（含停用）请走 `/api/v1/admin/suppliers`，那个接口要求 ADMIN。
    """
    records = await catalog_coordinator(session).list_suppliers(only_active=True)
    return [SupplierOut.model_validate(record) for record in records]


@router.get(
    "/api/v1/suppliers/all",
    response_model=list[SupplierOut],
    summary="列出全部供应商（含已停用、已过资质有效期）",
    dependencies=[
        Depends(require_roles(ROLE_PROCUREMENT, ROLE_FINANCE, ROLE_ADMIN))
    ],
)
async def list_all_suppliers(
    user: CurrentUser, session: SessionDep
) -> list[SupplierOut]:
    """采购/财务/管理员的**全量**供应商清单 —— 供应商绩效页的下拉数据源。

    为什么单开一条而不放宽 `/api/v1/admin/suppliers`：admin 路由组整体挂
    `require_roles(ADMIN)`，路由级依赖是**叠加**不是覆盖，放宽只能整组动 ——
    而供应商绩效（交付/验收/报价偏离）本来就放行这三个角色，让他们拿到
    同一份全量清单（含停用供应商：停用供应商的历史绩效仍是采购要回看的事实）
    与既有口径一致。合格清单（`/api/v1/suppliers`）保持不变：
    那是"可选供应商"，停用的不该回到可选列表里。
    """
    records = await catalog_coordinator(session).list_suppliers(
        only_active=False, only_qualified=False
    )
    return [SupplierOut.model_validate(record) for record in records]


@router.get(
    "/api/v1/suppliers/{supplier_id}/performance",
    response_model=SupplierPerformanceOut,
    summary="供应商绩效（交付 / 验收 / 价格）",
    dependencies=[
        Depends(require_roles(ROLE_PROCUREMENT, ROLE_FINANCE, ROLE_ADMIN))
    ],
)
async def supplier_performance(
    supplier_id: uuid.UUID, user: CurrentUser, session: SessionDep
) -> SupplierPerformanceOut:
    """一家的绩效：交付天数、验收合格率、报价偏离度，附全部订单供下钻。

    为什么只给采购/财务/管理员：里面直接暴露**同行报价与中标价的差额** ——
    申请人看到它，下次询价就会先打听别人报多少，比价的意义就没了。
    申请人要看自己的单，走 `/api/v1/requests/{id}`，那里有他自己的成交价。
    """
    view = await supplier_performance_coordinator(session).get(supplier_id)
    return SupplierPerformanceOut(
        supplier_id=view.supplier_id,
        supplier_name=view.supplier_name,
        supplier_code=view.supplier_code,
        active=view.active,
        delivery=DeliveryOut(
            order_count=view.delivery.order_count,
            delivered_count=view.delivery.delivered_count,
            avg_days=view.delivery.avg_days,
            p90_days=view.delivery.p90_days,
            undelivered_alert_count=view.delivery.undelivered_alert_count,
        ),
        on_time_delivery_rate=view.promised_delivery.on_time_delivery_rate,
        promised_delivered_count=view.promised_delivery.promised_delivered_count,
        promised_overdue_open_count=view.promised_delivery.promised_overdue_open_count,
        acceptance_rate=view.acceptance_rate,
        accepted_quantity=view.accepted_quantity,
        ordered_quantity=view.ordered_quantity,
        price_deviation=view.price_deviation,
        peer_quote_count=view.peer_quote_count,
        qualification_expires_at=view.qualification_expires_at,
        qualification_state=view.qualification_state,
        days_until_expiry=view.days_until_expiry,
        orders=[
            PerformanceOrderOut(
                order_no=order.order_no,
                request_id=order.request_id,
                amount_fen=order.amount_fen,
                ordered_at=order.ordered_at,
                promised_on=order.promised_on,
                received_at=order.received_at,
                delivery_days=order.delivery_days,
            )
            for order in view.orders
        ],
    )


# -------------------------------------------------------------------- 部门


@router.get("/api/v1/departments", response_model=list[DepartmentOut], summary="列出部门")
async def list_departments(
    user: CurrentUser, session: SessionDep
) -> list[DepartmentOut]:
    """**可选的**部门列表（只返回启用中的），供表单下拉用。

    两处收口（2026-10-03），与供应商列表同形：

    1. **要求登录**：原先是公开接口。这两个接口只在**登录后的界面**里用得到
       （预算页的部门下拉、新建申请页的品类下拉），公开没有任何收益；
    2. **`only_active` 收掉**：它是客户端可控的，传 `false` 就能拿到已停用的部门。
       与供应商那次一样 —— 最窄的角色不该有"要不要过滤"的决定权（OWASP 最小权限）。

    要看全部（含停用）请走 `/api/v1/admin/*`（要求 ADMIN）。
    """
    records = await catalog_coordinator(session).list_departments(
        only_active=True, limit=MAX_MASTER_DATA_ROWS
    )
    return [DepartmentOut.model_validate(record) for record in records]


# ---------------------------------------------------------------- 采购品类


@router.get("/api/v1/categories", response_model=list[CategoryOut], summary="列出采购品类")
async def list_categories(user: CurrentUser, session: SessionDep) -> list[CategoryOut]:
    """**可选的**品类列表（只返回启用中的），供表单下拉用。收口理由同 `list_departments`。"""
    records = await catalog_coordinator(session).list_categories(only_active=True)
    return [CategoryOut.model_validate(record) for record in records]


@router.get(
    "/api/v1/categories/{category_id}",
    response_model=CategoryOut,
    summary="查看采购品类",
    responses={404: {"description": "品类不存在"}},
)
async def get_category(
    category_id: uuid.UUID, user: CurrentUser, session: SessionDep
) -> CategoryOut:
    """单个品类。

    **要求登录**（2026-10-03）：它会把整份 `approval_policy` 带出来 ——
    金额阈值（1000 / 10000 / 100000 元）与各级审批角色。
    那是**内控结构信息**，匿名可得等于对外公开"多少钱需要谁批"。
    """
    record = await catalog_coordinator(session).get_category(category_id)
    return CategoryOut.model_validate(record)


# -------------------------------------------------------------------- 预算


@router.get(
    "/api/v1/budgets/mine",
    response_model=list[BudgetOut],
    summary="查看本部门预算",
)
async def list_my_budgets(
    user: CurrentUser,
    session: SessionDep,
    year: Annotated[int | None, Query(ge=2000, le=2100)] = None,
) -> list[BudgetOut]:
    """**当前账号所属部门**的预算。

    两处收口（2026-10-03），都是 M2 留下的：

    1. **要求登录**：原先是公开接口，未登录就能读到预算金额与部门/品类 id ——
       而预算是财务数据，不该匿名可读（内控指引第 7 号把预算审核列为付款前置）。
    2. **`department_id` 不再由调用方指定**：它必须从登录态推导。
       否则任何人传一个部门 id 就能看到别的部门有多少钱 ——
       这正是 M2 注释里写的"M3 起改为从登录态推导"，当时没做。

    没有部门的账号（如系统管理员）返回**空列表**：他本来就不属于任何部门。
    要看全部预算请走 `/api/v1/admin/budgets`（要求 ADMIN）。
    """
    if user.department_id is None:
        return []
    records = await catalog_coordinator(session).list_budgets(
        department_id=user.department_id, year=year
    )
    return [BudgetOut.model_validate(record) for record in records]


# ------------------------------------------------------- 预算看板（M7，只读）


class BudgetBoardOut(BudgetOut):
    """看板行 = 预算 + 部门名 + 品类名。

    名字由后端带出来，而不是让前端再查两个接口：财务没有"列出全部部门 / 品类"
    的权限（那是管理员接口），而且少两次往返就少两处可能 403 的地方。
    """

    department_name: str
    category_name: str


# 流水方向的唯一词表（列上有 CHECK 约束，库里只会出现这四类）。
BudgetKind = Literal["RESERVE", "RELEASE", "SPEND", "REFUND"]


class BudgetTransactionOut(BaseModel):
    """一条预算流水。`amount_fen` 永远是正数，方向由 `kind` 表达。"""

    id: uuid.UUID
    budget_id: uuid.UUID
    request_id: uuid.UUID
    request_code: str
    kind: BudgetKind
    amount_fen: int
    created_at: datetime


@router.get(
    "/api/v1/budgets",
    response_model=list[BudgetBoardOut],
    summary="预算看板（全部部门 / 品类）",
    dependencies=[Depends(require_roles(ROLE_FINANCE, ROLE_ADMIN))],
)
async def list_budgets_for_board(
    session: SessionDep,
    year: Annotated[int | None, Query(ge=2000, le=2100)] = None,
) -> list[BudgetBoardOut]:
    """**财务与管理员的预算看板**：部门 × 品类的总额 / 已预留 / 已花 / 可用。

    为什么单开一个接口，而不是把 `/admin/budgets` 的权限放宽：
    两个动作要分别收紧 —— **看钱**是财务的职责（内控指引第 7 号把"审核采购预算"
    列为付款前置），**改钱**只该留给管理员。混成一个接口就只能取两者的并集。

    可用额由前端按 `总额 − 已预留 − 已花` 算（公式的唯一落点在后端
    `domain/budget_policy.available_fen`，这里返回三个原始数字，不重复算一遍）。
    """
    rows = await catalog_coordinator(session).list_all_budgets(year=year)
    # 用 `model_validate` 而不是直接构造：金额字段带 `validation_alias`
    # （库里叫 `amount_total`，响应里叫 `amount_total_fen`），走别名一次就能对齐，
    # 与其它两个预算接口保持同一种写法。
    return [
        BudgetBoardOut.model_validate(
            {
                "id": record.id,
                "department_id": record.department_id,
                "category_id": record.category_id,
                "year": record.year,
                "amount_total": record.amount_total,
                "amount_reserved": record.amount_reserved,
                "amount_spent": record.amount_spent,
                "version": record.version,
                "department_name": department_name,
                "category_name": category_name,
            }
        )
        for record, department_name, category_name in rows
    ]


@router.get(
    "/api/v1/budgets/transactions",
    response_model=list[BudgetTransactionOut],
    summary="预算流水（RESERVE / RELEASE / SPEND）",
    dependencies=[Depends(require_roles(ROLE_FINANCE, ROLE_ADMIN))],
)
async def list_budget_transactions(
    session: SessionDep,
    budget_id: Annotated[uuid.UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[BudgetTransactionOut]:
    """最近的预算流水，**新到旧**，带申请单号。

    这张表是"账目对不对得上"的唯一依据：预留、释放（含差额）、结转各一条。
    看板上把它列出来，M7 验收里"能看到三类流水"就不再只能靠 SQL 验证。
    """
    rows = await catalog_coordinator(session).list_budget_transactions(
        budget_id=budget_id, limit=limit
    )
    return [
        BudgetTransactionOut(
            id=record.id,
            budget_id=record.budget_id,
            request_id=record.request_id,
            request_code=code,
            kind=cast(BudgetKind, record.kind),  # 列 CHECK 保证只有四类词表值
            amount_fen=record.amount,
            created_at=record.created_at,
        )
        for record, code in rows
    ]
