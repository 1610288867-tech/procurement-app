"""管理员接口：主数据的写入与配置。

这里是**三层校验的第一层（结构）**：用 Pydantic 把形状卡死 ——
role 只能是那 5 个之一、order 只能是 0..1000、steps 不能为空。

第二层（语义：路径白名单 / 整数分 / 零阈值兜底 / order 不重复）
在 `application/coordinators/catalog.py` 里调用 `domain/rules.py`。
第三层（每个步骤可达）在 M5。

M3 起这个路由组整体要求 `ADMIN` 角色（见下面的 router 定义）。
注意这是"**能不能用这个接口**"；"能看到哪些行"是另一套，见 domain/permissions.py。
"""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.coordinators.audit import AuditTrail
from app.application.coordinators.auth import UNSET_DEPARTMENT
from app.boundaries.deps import CurrentUser, auth_coordinator, require_roles
from app.boundaries.http.catalog import (
    BudgetOut,
    CategoryOut,
    DepartmentOut,
    SupplierOut,
    catalog_coordinator,
)
from app.database import get_session
from app.domain.permissions import ROLE_ADMIN
from app.errors import BusinessError
from app.infrastructure.repositories.audit_repo import AuditLogRepository

# 整组要求管理员：主数据是"配置"，不是日常业务动作。
# 挂在 router 上而不是逐个路由上 —— 少写 9 次，也就少 9 次漏写的机会。
router = APIRouter(
    prefix="/api/v1/admin",
    tags=["管理员·主数据"],
    dependencies=[Depends(require_roles(ROLE_ADMIN))],
)

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _audit_trail(
    request: Request, session: AsyncSession, user: Any
) -> AuditTrail:
    """一次管理员请求的审计上下文。

    审计与业务**共用同一个会话**：协调者在 commit 前调用 `record()`，
    因此不会出现"预算改了、审计没写"的窗口。`request_id` 从中间件写入的
    `request.state` 取，与访问日志/错误体是同一个 12 字符。
    """
    return AuditTrail(
        logs=AuditLogRepository(session),
        actor_id=user.id,
        actor_role=",".join(sorted(user.roles)) or None,
        request_id=getattr(request.state, "request_id", None),
    )


ApprovalRole = Literal["DEPT_MANAGER", "DEPT_HEAD", "PROCUREMENT", "FINANCE", "GM"]
ApprovalMode = Literal["SINGLE", "ALL"]


# ---------------------------------------------------- 审批策略（结构层）


class ApprovalStepIn(BaseModel):
    order: int = Field(ge=0, le=1000, description="审批顺序，决定审批链的先后")
    role: ApprovalRole
    mode: ApprovalMode = Field(default="SINGLE", description="SINGLE 或签 / ALL 会签")
    when: dict[str, Any] = Field(
        description="受限 DSL 条件；金额字段叫 amount_fen（单位：分），不是 amount"
    )
    clause_key: str | None = Field(
        default=None,
        max_length=64,
        description="这一级在落实哪一条制度条款（可选）。形状由服务端再校验："
        "大写字母数字分段、用 - 连接，如 EMERGENCY-PURCHASE-3.2",
    )
    clause_version: int | None = Field(
        default=None,
        ge=1,
        description="提交时命中的条款版本；绑定 clause_key 的新策略必须携带",
    )


class ApprovalPolicyIn(BaseModel):
    steps: list[ApprovalStepIn] = Field(min_length=1)
    skip_when_framework_contract: bool = False
    urgency_extra_step: ApprovalStepIn | None = None


class CategoryIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    code: str = Field(min_length=1, max_length=64)
    form_schema: dict[str, Any] = Field(default_factory=dict)
    approval_policy: ApprovalPolicyIn


class ApprovalPolicyPatch(BaseModel):
    approval_policy: ApprovalPolicyIn
    expected_version: int = Field(
        ge=1,
        description="发布前读到的品类版本；过期版本返回 409，防止并发发布互相覆盖",
    )


class SimulationStepOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    order: int
    role: str
    mode: str
    source: str
    clause_key: str | None = None
    clause_version: int | None = None


class PolicyScenarioOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    key: str
    label: str
    amount_fen: int
    context: dict[str, Any]


class ScenarioChainResultOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    scenario: PolicyScenarioOut
    current_chain: list[SimulationStepOut]
    candidate_chain: list[SimulationStepOut]


class PolicyChangeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    kind: str
    role: str
    detail: str
    current_order: int | None = None
    candidate_order: int | None = None
    scenario_key: str | None = None


class PolicySimulationIssueOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    policy: Literal["CURRENT", "CANDIDATE"]
    kind: str
    detail: str
    scenario_key: str | None = None
    role: str | None = None


class PolicySimulationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    scenario_results: list[ScenarioChainResultOut]
    changes: list[PolicyChangeOut]
    issues: list[PolicySimulationIssueOut]


class ApprovalPolicySimulationIn(BaseModel):
    approval_policy: ApprovalPolicyIn


# ---------------------------------------------------------------- 其余入参


class SupplierIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    code: str = Field(min_length=1, max_length=64)
    qualification_expires_at: str | None = Field(
        default=None, description="资质有效期，ISO-8601（如 2027-01-01T00:00:00+08:00）"
    )


class SupplierDisableIn(BaseModel):
    reason: str = Field(min_length=1, max_length=200, description="停用原因（要留痕）")


class DepartmentIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    code: str = Field(min_length=1, max_length=64)
    parent_id: uuid.UUID | None = None


class BudgetIn(BaseModel):
    department_id: uuid.UUID
    category_id: uuid.UUID
    year: int = Field(ge=2000, le=2100)
    amount_fen: int = Field(ge=0, description="预算总额，单位：分（1000 元 = 100000）")


class BudgetPatchIn(BaseModel):
    """改预算总额。**部门 / 年度 / 品类不可改** —— 它们是这条预算的身份。

    `expected_version` 必填：条件更新用 `WHERE version = ?` 做乐观锁。
    不传就等于"我看到的数字一定还是对的"，而这正是并发下最容易错的那件事。
    """

    amount_fen: int = Field(ge=0, description="新的预算总额，单位：分")
    expected_version: int = Field(ge=1, description="列表里读到的 version；不一致返回 409")


class OkOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    ok: bool = True


# -------------------------------------------------------------------- 供应商


@router.get(
    "/suppliers",
    response_model=list[SupplierOut],
    summary="列出供应商（含已停用、已过资质有效期）",
)
async def admin_list_suppliers(session: SessionDep) -> list[SupplierOut]:
    """管理员列表要看得全：停用的、资质过期的都得在这儿能查到。

    否则"这家供应商怎么不见了"就没法排查 —— 公开列表按规则把它们藏起来是对的，
    但管理端必须留有它们的痕迹（`disabled_reason` / `qualification_expires_at`）。
    """
    records = await catalog_coordinator(session).list_suppliers(
        only_active=False, only_qualified=False
    )
    return [SupplierOut.model_validate(record) for record in records]


@router.post(
    "/suppliers",
    response_model=SupplierOut,
    status_code=201,
    summary="新增供应商",
    responses={409: {"description": "供应商编码已存在"}},
)
async def admin_create_supplier(
    payload: SupplierIn, user: CurrentUser, request: Request, session: SessionDep
) -> SupplierOut:
    expiry = _parse_optional_datetime(payload.qualification_expires_at)
    record = await catalog_coordinator(
        session, audit=_audit_trail(request, session, user)
    ).create_supplier(
        name=payload.name, code=payload.code, qualification_expires_at=expiry
    )
    return SupplierOut.model_validate(record)


@router.post(
    "/suppliers/{supplier_id}/disable",
    response_model=OkOut,
    summary="停用供应商",
    responses={404: {"description": "供应商不存在或已停用"}},
)
async def admin_disable_supplier(
    supplier_id: uuid.UUID,
    payload: SupplierDisableIn,
    user: CurrentUser,
    request: Request,
    session: SessionDep,
) -> OkOut:
    await catalog_coordinator(
        session, audit=_audit_trail(request, session, user)
    ).disable_supplier(supplier_id=supplier_id, reason=payload.reason)
    return OkOut()


# -------------------------------------------------------------------- 部门


@router.post(
    "/departments",
    response_model=DepartmentOut,
    status_code=201,
    summary="新增部门",
    responses={409: {"description": "部门编码已存在"}, 422: {"description": "上级部门不存在"}},
)
async def admin_create_department(
    payload: DepartmentIn, user: CurrentUser, request: Request, session: SessionDep
) -> DepartmentOut:
    record = await catalog_coordinator(
        session, audit=_audit_trail(request, session, user)
    ).create_department(
        name=payload.name, code=payload.code, parent_id=payload.parent_id
    )
    return DepartmentOut.model_validate(record)


# ---------------------------------------------------------------- 采购品类


@router.get(
    "/categories",
    response_model=list[CategoryOut],
    summary="列出采购品类（含已停用）",
)
async def admin_list_categories(session: SessionDep) -> list[CategoryOut]:
    records = await catalog_coordinator(session).list_categories(only_active=False)
    return [CategoryOut.model_validate(record) for record in records]


@router.post(
    "/categories",
    response_model=CategoryOut,
    status_code=201,
    summary="新增采购品类",
    responses={
        409: {"description": "品类编码已存在"},
        422: {"description": "审批策略结构或语义不合法"},
    },
)
async def admin_create_category(
    payload: CategoryIn, user: CurrentUser, request: Request, session: SessionDep
) -> CategoryOut:
    record = await catalog_coordinator(
        session, audit=_audit_trail(request, session, user)
    ).create_category(
        name=payload.name,
        code=payload.code,
        form_schema=payload.form_schema,
        # 第一层（Pydantic）已经过了，这里交给第二层（语义）继续查
        approval_policy=payload.approval_policy.model_dump(),
    )
    return CategoryOut.model_validate(record)


@router.put(
    "/categories/{category_id}/approval-policy",
    response_model=CategoryOut,
    summary="发布审批策略（expected_version 乐观锁，版本号 +1）",
    responses={
        404: {"description": "品类不存在"},
        409: {"description": "expected_version 已过期"},
        422: {"description": "策略不合法"},
    },
)
async def admin_update_approval_policy(
    category_id: uuid.UUID,
    payload: ApprovalPolicyPatch,
    user: CurrentUser,
    request: Request,
    session: SessionDep,
) -> CategoryOut:
    record = await catalog_coordinator(
        session, audit=_audit_trail(request, session, user)
    ).update_approval_policy(
        category_id=category_id,
        approval_policy=payload.approval_policy.model_dump(),
        expected_version=payload.expected_version,
    )
    return CategoryOut.model_validate(record)


@router.post(
    "/categories/{category_id}/approval-policy/simulate",
    response_model=PolicySimulationOut,
    summary="模拟候选审批策略（只读）",
    responses={404: {"description": "品类不存在"}},
)
async def admin_simulate_approval_policy(
    category_id: uuid.UUID,
    payload: ApprovalPolicySimulationIn,
    session: SessionDep,
) -> PolicySimulationOut:
    result = await catalog_coordinator(session).simulate_approval_policy(
        category_id=category_id,
        candidate_policy=payload.approval_policy.model_dump(),
    )
    return PolicySimulationOut.model_validate(result)


# -------------------------------------------------------------------- 预算


@router.get("/budgets", response_model=list[BudgetOut], summary="列出预算")
async def admin_list_budgets(
    session: SessionDep,
    department_id: uuid.UUID | None = None,
    year: int | None = None,
) -> list[BudgetOut]:
    records = await catalog_coordinator(session).list_budgets(
        department_id=department_id, year=year
    )
    return [BudgetOut.model_validate(record) for record in records]


@router.post(
    "/budgets",
    response_model=BudgetOut,
    status_code=201,
    summary="新增预算（部门 × 年度 × 品类）",
    responses={409: {"description": "该组合的预算已存在"}, 422: {"description": "部门或品类不存在"}},
)
async def admin_create_budget(
    payload: BudgetIn, user: CurrentUser, request: Request, session: SessionDep
) -> BudgetOut:
    record = await catalog_coordinator(
        session, audit=_audit_trail(request, session, user)
    ).create_budget(
        department_id=payload.department_id,
        category_id=payload.category_id,
        year=payload.year,
        amount_fen=payload.amount_fen,
    )
    return BudgetOut.model_validate(record)


@router.patch(
    "/budgets/{budget_id}",
    response_model=BudgetOut,
    summary="修改预算总额（乐观锁 + 不低于已预留 + 已花）",
    responses={
        404: {"description": "预算不存在"},
        409: {"description": "版本不一致（别人刚改过）"},
        422: {"description": "新总额低于已预留 + 已花"},
    },
)
async def admin_update_budget(
    budget_id: uuid.UUID,
    payload: BudgetPatchIn,
    user: CurrentUser,
    request: Request,
    session: SessionDep,
) -> BudgetOut:
    record = await catalog_coordinator(
        session, audit=_audit_trail(request, session, user)
    ).update_budget_total(
        budget_id=budget_id,
        amount_fen=payload.amount_fen,
        expected_version=payload.expected_version,
    )
    return BudgetOut.model_validate(record)


# ---------------------------------------------------------------- 账号（M16 / 16.1）


#: 建号能授予的角色。**结构层就把范围卡死**：认不出的角色不该走到用例层。
UserRole = Literal[
    "REQUESTER",
    "DEPT_MANAGER",
    "DEPT_HEAD",
    "PROCUREMENT",
    "FINANCE",
    "GM",
    "RECEIVER",
    "ADMIN",
]


class UserIn(BaseModel):
    """建号入参。

    `password` 只在请求里出现一次，落库的是 argon2id 哈希（与登录同一套）。
    最小长度在这里与用例层各卡一次：边界层给人看得懂的错误，用例层挡住
    "绕过接口直接调协调者"的路径。
    """

    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=1, max_length=200)
    roles: list[UserRole] = Field(min_length=1, max_length=8)
    department_id: uuid.UUID | None = None


class UserOut(BaseModel):
    """建号结果。**不回显任何口令/哈希** —— 响应体里出现哈希也是泄漏面。"""

    id: uuid.UUID
    username: str
    full_name: str
    department_id: uuid.UUID | None
    roles: list[str]
    active: bool
    created_at: datetime


@router.post(
    "/users",
    response_model=UserOut,
    status_code=201,
    summary="建号（管理员）：授权角色 + 口令走与登录同一套哈希",
    responses={
        409: {"description": "用户名已存在"},
        422: {"description": "口令太短 / 角色不认识 / 部门不存在"},
    },
)
async def admin_create_user(
    payload: UserIn, user: CurrentUser, request: Request, session: SessionDep
) -> UserOut:
    """建一个能登录的账号。

    `user` 参数让"谁建的号"进入审计（批次 A2）；建号动作本身由
    `AuthCoordinator.create_account` 落库，审计与它在同一个事务里。
    部门先查一次：外键违约会表现为 500，而这里该是 422 + 一句人话。
    """
    if payload.department_id is not None:
        await catalog_coordinator(session).require_department(payload.department_id)

    record, roles = await auth_coordinator(
        session, audit=_audit_trail(request, session, user)
    ).create_account(
        username=payload.username,
        password=payload.password,
        full_name=payload.full_name,
        roles=payload.roles,
        department_id=payload.department_id,
    )
    return UserOut(
        id=record.id,
        username=record.username,
        full_name=record.full_name,
        department_id=record.department_id,
        roles=roles,
        active=record.active,
        created_at=record.created_at,
    )


# ---------------------------------------------------------------- 账号生命周期（审查添加项 2）


class UserListOut(BaseModel):
    items: list[UserOut]
    total: int
    limit: int
    offset: int


class UserPatchIn(BaseModel):
    """改账号（姓名/角色/部门）。只改**传了的**字段；角色整体替换。"""

    full_name: str | None = Field(default=None, min_length=1, max_length=200)
    roles: list[UserRole] | None = Field(default=None, min_length=1, max_length=8)
    department_id: uuid.UUID | None = None


class UserPasswordResetIn(BaseModel):
    password: str = Field(min_length=8, max_length=128)


@router.get(
    "/users",
    response_model=UserListOut,
    summary="账号列表（用户名/姓名包含匹配 + 分页）",
)
async def admin_list_users(
    session: SessionDep,
    _user: CurrentUser,
    q: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> UserListOut:
    items, total = await auth_coordinator(session).list_accounts(
        q=q, limit=limit, offset=offset
    )
    return UserListOut(
        items=[UserOut.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.patch(
    "/users/{user_id}",
    response_model=UserOut,
    summary="改账号：姓名 / 角色（整体替换）/ 部门（写审计；允许编辑本人）",
    responses={
        404: {"description": "账号不存在"},
        409: {
            "description": (
                "会把系统最后一名启用状态的 ADMIN 降级（LAST_ACTIVE_ADMIN）；"
                "编辑本人允许（D3，2026-12-22），停用/重置口令才禁本人"
            )
        },
        422: {"description": "角色不认识 / 姓名为空 / 部门不存在"},
    },
)
async def admin_update_user(
    user_id: uuid.UUID,
    payload: UserPatchIn,
    user: CurrentUser,
    request: Request,
    session: SessionDep,
) -> UserOut:
    if payload.department_id is not None:
        await catalog_coordinator(session).require_department(payload.department_id)
    record = await auth_coordinator(
        session, audit=_audit_trail(request, session, user)
    ).update_account(
        user_id=user_id,
        actor_id=user.id,
        full_name=payload.full_name,
        roles=payload.roles,
        # 2A.5（2026-12-22）：用 model_fields_set 区分「没传」与「显式 null」——
        # 显式 null 真正清空部门（页面"无部门"选项生效），没传保持不动。
        department_id=(
            payload.department_id
            if "department_id" in payload.model_fields_set
            else UNSET_DEPARTMENT
        ),
    )
    return UserOut.model_validate(record)


@router.post(
    "/users/{user_id}/disable",
    response_model=UserOut,
    summary="停用账号（旧令牌立刻失效，写审计）",
    responses={
        404: {"description": "账号不存在"},
        409: {"description": "不能对本人执行"},
    },
)
async def admin_disable_user(
    user_id: uuid.UUID,
    user: CurrentUser,
    request: Request,
    session: SessionDep,
) -> UserOut:
    record = await auth_coordinator(
        session, audit=_audit_trail(request, session, user)
    ).set_account_active(user_id=user_id, actor_id=user.id, active=False)
    return UserOut.model_validate(record)


@router.post(
    "/users/{user_id}/enable",
    response_model=UserOut,
    summary="解冻账号（写审计）",
    responses={
        404: {"description": "账号不存在"},
        409: {"description": "不能对本人执行"},
    },
)
async def admin_enable_user(
    user_id: uuid.UUID,
    user: CurrentUser,
    request: Request,
    session: SessionDep,
) -> UserOut:
    record = await auth_coordinator(
        session, audit=_audit_trail(request, session, user)
    ).set_account_active(user_id=user_id, actor_id=user.id, active=True)
    return UserOut.model_validate(record)


@router.post(
    "/users/{user_id}/reset-password",
    response_model=UserOut,
    summary="重置口令（旧令牌当场作废；口令与哈希不进审计）",
    responses={
        404: {"description": "账号不存在"},
        409: {"description": "不能对本人执行"},
        422: {"description": "口令太短"},
    },
)
async def admin_reset_user_password(
    user_id: uuid.UUID,
    payload: UserPasswordResetIn,
    user: CurrentUser,
    request: Request,
    session: SessionDep,
) -> UserOut:
    await auth_coordinator(
        session, audit=_audit_trail(request, session, user)
    ).reset_account_password(user_id=user_id, actor_id=user.id, password=payload.password)
    # 重置后回读一份最新资料（响应不含任何口令信息）
    record = await auth_coordinator(session).get_account(user_id)
    return UserOut.model_validate(record)


def _parse_optional_datetime(raw: str | None):
    """把 ISO-8601 文本转成 datetime；空值返回 None。

    非法格式直接 422 —— 边界层负责把"输入形状"卡住，
    不要让它带着错误的数据往下走。
    """
    if raw is None or raw == "":
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError as exc:
        raise BusinessError(
            f"qualification_expires_at 不是合法的 ISO-8601 时间：{raw}",
            status_code=422,
            code="INVALID_DATETIME",
        ) from exc
