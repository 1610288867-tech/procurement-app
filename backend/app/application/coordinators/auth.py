"""认证用例（M3）：登录、刷新、登出、当前账号。

事务边界在这一层；口令与令牌的算法在 `infrastructure/security.py`；
"能看到多宽"在 `domain/permissions.py`。这里只负责把它们串起来，
并把失败翻译成 401 / 429。

============================ 三件容易做错的事 ============================
1. **登录失败不区分"用户不存在"和"口令错误"**：响应完全一样。
   区分开来等于给攻击者一个免费的账号枚举接口。
2. **冻结判定要连 token_version 一起比对**：只看 `active` 的话，
   冻结前签发的令牌能一直用到自己过期为止。
3. **限流按用户名记，成功即清零**：否则输错 4 次、过很久再错 1 次也会被锁。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from app.application.coordinators.audit import AuditTrail
from app.application.ports import UnitOfWork, UserRepositoryPort, UserView
from app.domain.org import ancestor_ids, descendant_ids, parent_map
from app.domain.permissions import (
    ALL_ROLES,
    DEPARTMENT_SCOPED_ROLES,
    ROLE_ADMIN,
    Visibility,
    resolve_visibility,
)
from app.errors import (
    BusinessError,
    NotFoundError,
    TooManyAttemptsError,
    UnauthorizedError,
)
from app.infrastructure.login_throttle import LoginThrottle
from app.infrastructure.security import (
    TokenError,
    TokenKind,
    create_token,
    decode_token,
    hash_password,
    verify_password,
)

# 有效期写死在这里，不给它开关（配置项保持个位数）。
ACCESS_TTL_SECONDS = 900  # 15 分钟
REFRESH_TTL_SECONDS = 7 * 24 * 3600  # 7 天

#: 新建账号的口令最短长度。**登录侧不校验长度**（老账号可能是更短的口令），
#: 只有"造新账号"这一道门要求 —— 校验放在登录里会让既有账号突然登不上。
MIN_PASSWORD_LENGTH = 8

# 口令错误时对外一律用这一句，别把"用户不存在"单独说出来
_LOGIN_FAILED = "用户名或密码不正确"

#: 固定哑哈希（审查 2A.3，2026-12-22）。账号不存在/停用时也跑一次同价的
#: Argon2 校验 —— 否则"响应快了上百毫秒"本身就是账号存在性的旁路信号。
#: 它永远校验失败，只贡献耗时；模块导入时算一次，不在请求路径上反复算。
_DUMMY_PASSWORD_HASH = hash_password("timing-equalizer-for-missing-accounts")


class _Unset:
    """「字段没传」的哨兵（审查 2A.5，2026-12-22）。

    PATCH 的 `department_id: UUID | None` 有两种"空"：**没传**（不动）
    和**显式 null**（清空部门）。两者混在一个 None 里，前端"无部门"
    选项就永远清不掉部门。边界层用 `model_fields_set` 区分后传哨兵进来。
    """

    def __repr__(self) -> str:  # pragma: no cover - 排障用
        return "UNSET"


UNSET_DEPARTMENT = _Unset()


@dataclass(frozen=True)
class Principal:
    """已登录用户。角色已过滤成"认识的那些"，认不出的一律丢掉。"""

    id: uuid.UUID
    username: str
    full_name: str
    department_id: uuid.UUID | None
    roles: tuple[str, ...]

    def has_any(self, *allowed: str) -> bool:
        return bool(set(self.roles) & set(allowed))

    @property
    def visibility(self) -> Visibility:
        """数据级权限：这个用户能看到的行的范围（M4 起写进 WHERE）。"""
        return resolve_visibility(self.roles)


@dataclass(frozen=True)
class LoginResult:
    principal: Principal
    access_token: str
    refresh_token: str


class AuthCoordinator:
    def __init__(
        self,
        *,
        users: UserRepositoryPort,
        uow: UnitOfWork,
        secret: str,
        throttle: LoginThrottle,
        audit: AuditTrail | None = None,
        approvals: Any | None = None,
        catalog: Any | None = None,
    ) -> None:
        self._users = users
        self._uow = uow
        self._secret = secret
        self._throttle = throttle
        # 审计（批次 A2）：只有管理员建号接口会注入。登录/刷新不写。
        self._audit = audit
        # D5 待办守卫（2026-12-22）：停用/改部门/去角色前查名下待办。
        # 审批仓库按 ApprovalRepositoryPort 结构注入；品类仓库给部门树。
        self._approvals = approvals
        self._catalog = catalog

    # ---------------------------------------------------------------- 登录

    async def login(self, *, username: str, password: str) -> LoginResult:
        key = username.strip().lower()
        now = time.time()

        # **锁定期间仍然校验密码，密码正确就放行**（2026-12-21 修正）：
        # 旧写法"先查锁再验密码"给了一条零成本的恶意锁定通道 —— 任何人
        # 对着同事的用户名输错 5 次密码，就能把人锁在门外 5 分钟。
        # 现在锁定的语义是"这个窗口内的**错误尝试**到此为止"：
        # 密码错误 → 429（不透露"密码其实是对的"）；密码正确 → 放行并清零。
        # 爆破上限不变：每个窗口仍然只能错 5 次。
        #
        # ============================ 但校验本身要限频（口径④） ============================
        # B 组⑦留下另一面：锁定期间每次尝试都**真的跑 Argon2**（故意设计成
        # 上百毫秒的慢哈希），答错 429 且不记失败 —— 猜测带宽退化为吞吐，
        # NOW 里"爆破上限不变"不再成立（2026-12-21 全项目审查 P1#1）。
        # 现在锁定窗口内每 60 秒只放行**一次**真实校验（`take_verify_lease`，
        # 多实例安全的原子租约）：没拿到租约直接 429，连 Argon2 都不跑。
        # 被恶意锁定的同事最多等 60 秒就能登进来；300 秒窗口 ≤ 5 次校验，
        # 猜测上限回到与原口径一致。
        locked = await self._throttle.is_locked(key, now=now)
        if locked:
            wait = await self._throttle.take_verify_lease(key, now=now)
            if wait is not None:
                # 429 带 Retry-After（审查 2A.4，2026-12-22）：锁定窗口内的
                # 校验限频——还要等几秒租约刚告诉过我们，原样给出去。
                raise TooManyAttemptsError(retry_after_seconds=wait)

        user = await self._users.find_by_username(key)
        # Argon2 是 CPU 密集的慢哈希：在事件循环上同步跑，一次登录就能把
        # 整个服务的响应拖住（未登录可持续占用事件循环 —— 同一轮审查点名）。
        # 挪进线程池，事件循环不被阻塞。
        # 账号不存在/停用时跑**固定哑哈希**（2A.3）：两条路径的耗时形状一致，
        # "账号在不在"不再能从响应时间上读出来。
        if user is not None and user.active:
            password_ok = await asyncio.to_thread(
                verify_password, password, user.password_hash
            )
        else:
            await asyncio.to_thread(verify_password, password, _DUMMY_PASSWORD_HASH)
            password_ok = False
        if locked and not password_ok:
            # 密码错 + 锁定中：Retry-After 给"锁定还要多久解除"
            # （最早一条窗口内失败 + 窗口长），不是下一次校验的间隔。
            raise TooManyAttemptsError(
                retry_after_seconds=await self._throttle.retry_after(key, now=now)
            )

        if not password_ok:
            # 不存在 / 已冻结 / 口令不对，对外表现完全一致
            await self._throttle.record_failure(key, now=now)
            raise UnauthorizedError(_LOGIN_FAILED, code="INVALID_CREDENTIALS")

        await self._throttle.clear(key)
        assert user is not None  # noqa: S101 - password_ok 已蕴含 user 不为 None
        principal = await self._build_principal(user)
        return LoginResult(
            principal=principal,
            access_token=self._sign(user, kind="access", ttl=ACCESS_TTL_SECONDS),
            refresh_token=self._sign(user, kind="refresh", ttl=REFRESH_TTL_SECONDS),
        )

    # ---------------------------------------------------------------- 建号

    async def create_account(
        self,
        *,
        username: str,
        password: str,
        full_name: str,
        roles: Sequence[str],
        department_id: uuid.UUID | None = None,
    ) -> tuple[UserView, list[str]]:
        """管理员建号（M16 / 16.1）。

        ============================ 三个必须在同一层解决的事 ============================
        1. **用户名要按登录时的规则存**：`login()` 会 `strip().lower()`，
           所以这里也存小写 —— 否则建出来的账号用输入的大写永远登不上，
           而且报错是"用户名或密码不正确"，指向口令而不是用户名。
        2. **口令走同一套哈希**：`hash_password` 就是登录时
           `verify_password` 的对应函数。换一种哈希等于建出一个登不上的号。
        3. **重名交给数据库唯一约束**（`UserRepository.create_user` 已经翻了 409），
           不在这里"先查再插"：并发建同一个名字时只有唯一约束挡得住。

        角色先做**形状校验**（认不认识、去重、保持顺序），再落库；
        未知角色直接 422 —— 悄悄丢掉的话，建号看起来成功、人却审不了任何单子。
        """
        normalized = username.strip().lower()
        if not normalized:
            raise BusinessError(
                "用户名不能为空", status_code=422, code="INVALID_USERNAME"
            )
        if len(password) < MIN_PASSWORD_LENGTH:
            raise BusinessError(
                f"口令至少 {MIN_PASSWORD_LENGTH} 位",
                status_code=422,
                code="WEAK_PASSWORD",
            )

        cleaned: list[str] = []
        unknown: list[str] = []
        for raw in roles:
            role = raw.strip().upper()
            if role not in ALL_ROLES:
                unknown.append(raw)
            elif role not in cleaned:
                cleaned.append(role)
        if unknown:
            raise BusinessError(
                "不认识的角色：" + "、".join(unknown), status_code=422, code="INVALID_ROLE"
            )
        if not cleaned:
            raise BusinessError(
                "新建账号至少要有一个角色", status_code=422, code="NO_ROLE"
            )

        user = await self._users.create_user(
            username=normalized,
            password_hash=hash_password(password),
            full_name=full_name.strip(),
            department_id=department_id,
        )
        for role in cleaned:
            await self._users.add_role(user_id=user.id, role=role)
        if self._audit is not None:
            await self._audit.record(
                action="USER_CREATE",
                target_type="user",
                target_id=str(user.id),
                before=None,
                # **绝不写口令或哈希**：审计会被管理员看到，也会长期保留。
                after={
                    "id": str(user.id),
                    "username": user.username,
                    "full_name": user.full_name,
                    "department_id": (
                        str(user.department_id) if user.department_id else None
                    ),
                    "roles": list(cleaned),
                    "active": bool(user.active),
                },
            )
        await self._uow.commit()
        return user, cleaned

    # ------------------------------------------ 账号生命周期（审查添加项 2）

    async def list_accounts(
        self,
        *,
        q: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """账号列表（管理员）。每行带角色；分页上限 200。"""
        rows, total = await self._users.list_users(q=q, limit=limit, offset=offset)
        items: list[dict[str, Any]] = []
        for row in rows:
            items.append(
                {
                    "id": str(row.id),
                    "username": row.username,
                    "full_name": row.full_name,
                    "department_id": (
                        str(row.department_id) if row.department_id else None
                    ),
                    "roles": await self._users.roles_of(row.id),
                    "active": bool(row.active),
                    "created_at": row.created_at.isoformat(),
                }
            )
        return items, total

    async def set_account_active(
        self, *, user_id: uuid.UUID, actor_id: uuid.UUID, active: bool
    ) -> dict[str, Any]:
        """停用 / 解冻账号。

        停用与解冻都让 `token_version` 前进（仓库层一条 UPDATE）：
        旧令牌立刻失效，"停了还能用"不存在。**不能操作本人** ——
        版本号一涨，管理员自己的会话当场断线，而这是最容易误触的操作。
        """
        if user_id == actor_id:
            raise BusinessError(
                "不能对当前登录的账号本人执行停用/解冻（会立刻断掉自己的会话）",
                status_code=409,
                code="SELF_ACCOUNT_ACTION",
            )
        user = await self._users.find_by_id(user_id)
        if user is None:
            raise NotFoundError(f"账号不存在：{user_id}")
        if not active:
            await self._require_no_pending_todos(
                user_id=user_id,
                roles_after=await self._users.roles_of(user_id),
                department_ids_covered=await self._department_coverage(
                    user.department_id, user.department_id
                ),
            )
        changed = await self._users.set_active(user_id, active=active)
        roles = await self._users.roles_of(user_id)
        if self._audit is not None and changed:
            await self._audit.record(
                action="USER_SET_ACTIVE",
                target_type="user",
                target_id=str(user_id),
                before={"active": not active},
                after={"active": active, "username": user.username},
            )
        await self._uow.commit()
        return {
            "id": str(user_id),
            "username": user.username,
            "full_name": user.full_name,
            "department_id": str(user.department_id) if user.department_id else None,
            "roles": roles,
            "active": active if changed else bool(user.active),
            "created_at": user.created_at.isoformat(),
        }

    async def update_account(
        self,
        *,
        user_id: uuid.UUID,
        actor_id: uuid.UUID,
        full_name: str | None,
        roles: Sequence[str] | None,
        department_id: uuid.UUID | None | _Unset = UNSET_DEPARTMENT,
    ) -> dict[str, Any]:
        """改姓名 / 角色 / 部门。只改**传了的**字段；角色整体替换（先删后插）。

        角色与建号同一套形状校验：认不出直接 422，不许悄悄丢掉；
        审计记 before/after，改了什么一眼能对上。

        ============================ 本人编辑与最后管理员（D3，2026-12-22） ============================
        管理员**可以**编辑自己（改姓名是日常动作；改角色/部门也允许提交），
        但**任何**一次把账号从 ADMIN 改掉的提交都要过"至少剩一名活跃 ADMIN"
        的数据库守卫：先 `lock_active_admins` 把管理员集合锁住串行化，
        改完后"这次改动之外还剩几名"为 0 就 409 —— 没有守卫的话，
        最后一名管理员一个操作就能把自己降级成谁都管不了的孤儿系统；
        只在写后数一遍则挡不住两个管理员并发互降（双方都读到对方未提交的旧行）。
        """
        _ = actor_id  # 本人编辑不再被拦（D3=A）；入参保留供调用方/审计追溯
        user = await self._users.find_by_id(user_id)
        if user is None:
            raise NotFoundError(f"账号不存在：{user_id}")
        before_roles = await self._users.roles_of(user_id)
        before = {
            "full_name": user.full_name,
            "department_id": str(user.department_id) if user.department_id else None,
            "roles": list(before_roles),
        }

        after_full_name = user.full_name
        if full_name is not None:
            cleaned_name = full_name.strip()
            if not cleaned_name:
                raise BusinessError(
                    "姓名不能为空", status_code=422, code="INVALID_FULL_NAME"
                )
            after_full_name = cleaned_name
            await self._users.set_full_name(user_id, cleaned_name)

        after_department: uuid.UUID | None = user.department_id
        if not isinstance(department_id, _Unset):
            # 2A.5：显式 null = 真正清空部门（"无部门"选项生效）；没传 = 不动。
            await self._users.set_department(user_id, department_id)
            after_department = department_id

        # D5（2026-12-22）：改部门/去角色都可能把某些当前级待办变成"没人能办"。
        # 覆盖范围取**新旧部门的并集**：他在旧部门的独苗待办不因搬走而卸责。
        cleaned_roles: list[str] | None = None
        if roles is not None:
            cleaned_roles = self._clean_roles(list(roles))
        if roles is not None or not isinstance(department_id, _Unset):
            await self._require_no_pending_todos(
                user_id=user_id,
                roles_after=cleaned_roles if cleaned_roles is not None else before_roles,
                department_ids_covered=await self._department_coverage(
                    user.department_id, after_department
                ),
            )

        after_roles = before_roles
        if roles is not None:
            cleaned = cleaned_roles if cleaned_roles is not None else []
            demotes_admin = ROLE_ADMIN in before_roles and ROLE_ADMIN not in cleaned
            if demotes_admin:
                await self._users.lock_active_admins()
            await self._users.replace_roles(user_id, cleaned)
            if demotes_admin:
                remaining = await self._users.count_active_admins(exclude_user_id=user_id)
                if remaining == 0:
                    raise BusinessError(
                        "系统至少要保留一名启用状态的 ADMIN 账号；"
                        "请先把 ADMIN 角色授予其他启用账号再降级这一位",
                        status_code=409,
                        code="LAST_ACTIVE_ADMIN",
                    )
            after_roles = cleaned

        if self._audit is not None:
            await self._audit.record(
                action="USER_UPDATE",
                target_type="user",
                target_id=str(user_id),
                before=before,
                after={
                    "full_name": after_full_name,
                    "department_id": (
                        str(after_department) if after_department else None
                    ),
                    "roles": list(after_roles),
                },
            )
        await self._uow.commit()
        return {
            "id": str(user_id),
            "username": user.username,
            "full_name": after_full_name,
            "department_id": str(after_department) if after_department else None,
            "roles": list(after_roles),
            "active": bool(user.active),
            "created_at": user.created_at.isoformat(),
        }

    async def reset_account_password(
        self, *, user_id: uuid.UUID, actor_id: uuid.UUID, password: str
    ) -> None:
        """管理员重置口令。旧令牌**当场作废**（版本 +1），口令与哈希不进审计。"""
        if user_id == actor_id:
            raise BusinessError(
                "不能由管理员端重置当前登录账号自己的口令（会立刻断掉自己的会话）",
                status_code=409,
                code="SELF_ACCOUNT_ACTION",
            )
        user = await self._users.find_by_id(user_id)
        if user is None:
            raise NotFoundError(f"账号不存在：{user_id}")
        if len(password) < MIN_PASSWORD_LENGTH:
            raise BusinessError(
                f"口令至少 {MIN_PASSWORD_LENGTH} 位",
                status_code=422,
                code="WEAK_PASSWORD",
            )
        await self._users.set_password_hash(user_id, hash_password(password))
        if self._audit is not None:
            await self._audit.record(
                action="USER_PASSWORD_RESET",
                target_type="user",
                target_id=str(user_id),
                before=None,
                # 只有"发生了"这件事；口令原文与哈希都不落审计
                after={"username": user.username},
            )
        await self._uow.commit()

    async def get_account(self, user_id: uuid.UUID) -> dict[str, Any]:
        """单个账号资料（管理员）。不存在 → 404。"""
        user = await self._users.find_by_id(user_id)
        if user is None:
            raise NotFoundError(f"账号不存在：{user_id}")
        return {
            "id": str(user.id),
            "username": user.username,
            "full_name": user.full_name,
            "department_id": str(user.department_id) if user.department_id else None,
            "roles": await self._users.roles_of(user.id),
            "active": bool(user.active),
            "created_at": user.created_at.isoformat(),
        }

    async def _department_coverage(
        self,
        old_department: uuid.UUID | None,
        new_department: uuid.UUID | None,
    ) -> frozenset[uuid.UUID] | None:
        """改动前后他都能覆盖的**部门子树并集**（办事口径：本部门 + 全部子部门）。

        改部门时取新旧并集：他在旧部门的独苗待办不因搬走而卸责。
        两个都是空时返回空集 —— 部门级角色覆盖不到任何申请（守卫按此判定）。
        """
        if self._catalog is None:  # pragma: no cover - 生产装配总是注入
            return None
        roots = {dept for dept in (old_department, new_department) if dept is not None}
        if not roots:
            return frozenset()
        departments = await self._catalog.list_departments(only_active=False)
        parents = parent_map((row.id, row.parent_id) for row in departments)
        covered: set[uuid.UUID] = set()
        for root in roots:
            covered.add(root)
            covered.update(descendant_ids(root, parents))
        return frozenset(covered)

    async def _require_no_pending_todos(
        self,
        *,
        user_id: uuid.UUID,
        roles_after: Sequence[str],
        department_ids_covered: frozenset[uuid.UUID] | None,
    ) -> None:
        """D5（2026-12-22 拍板）：停用/改部门/去角色时名下有待办 → 409 并附数量。

        「名下待办」口径（与建链/办事判据同源）：

            ① **直接指派**给他（会签）的当前级任务 —— 指派不会自动转交；
            ② 未指派、按角色可见，且他**是该角色在候选范围里的唯一启用持有人**
               的任务 —— 候选范围与建链一致（申请部门及其上级链）；
               部门级角色还要求申请在他覆盖的部门子树里，全局角色不限部门。

        委托转办功能未立项（DECISIONS"不做"范围），所以只能先办完再动账号；
        文案里把待办说清楚，管理员知道要先等流程走完。
        """
        if self._approvals is None or self._catalog is None:
            return  # pragma: no cover - 生产装配总是注入
        role_set = set(roles_after)
        rows = await self._approvals.list_pending_step_tasks()
        assigned = sum(1 for task, _department in rows if task.assignee_id == user_id)
        conflicts: list[str] = []
        if assigned:
            conflicts.append(f"{assigned} 条直接指派给他的待办审批")
        departments = await self._catalog.list_departments(only_active=False)
        parents = parent_map((row.id, row.parent_id) for row in departments)
        holder_cache: dict[tuple[str, tuple[str, ...]], int] = {}
        for task, request_department in rows:
            if task.assignee_id is not None or task.role not in role_set:
                continue
            if task.role in DEPARTMENT_SCOPED_ROLES:
                covered = (
                    department_ids_covered is not None
                    and request_department in department_ids_covered
                )
            else:
                covered = True  # 全局角色的候选范围不限部门
            if not covered:
                continue
            upward = {request_department, *ancestor_ids(request_department, parents)}
            key = (task.role, tuple(sorted(str(item) for item in upward)))
            if key not in holder_cache:
                holders = await self._users.find_by_role(
                    task.role, department_ids=upward
                )
                holder_cache[key] = len(holders)
            if holder_cache[key] <= 1:
                conflicts.append(
                    f"还有 {task.role} 角色的待办审批只有他能办"
                    f"（第 {task.step_order} 级）"
                )
        if conflicts:
            raise BusinessError(
                "该账号名下有待办审批，处理完再执行该操作（转办功能未上线）：" + "；".join(conflicts),
                status_code=409,
                code="ACCOUNT_HAS_PENDING_TODOS",
            )

    def _clean_roles(self, roles: list[str]) -> list[str]:
        """角色形状校验（与建号同一套）：去空白、统一大写、去重、拒未知。"""
        cleaned: list[str] = []
        unknown: list[str] = []
        for raw in roles:
            role = raw.strip().upper()
            if role not in ALL_ROLES:
                unknown.append(raw)
            elif role not in cleaned:
                cleaned.append(role)
        if unknown:
            raise BusinessError(
                "不认识的角色：" + "、".join(unknown), status_code=422, code="INVALID_ROLE"
            )
        if not cleaned:
            raise BusinessError(
                "账号至少要有一个角色", status_code=422, code="NO_ROLE"
            )
        return cleaned

    # ---------------------------------------------------------------- 凭令牌

    async def principal_from_token(
        self, raw: str, *, kind: TokenKind = "access"
    ) -> Principal:
        """把 Cookie 里的令牌换成当前用户。任何一步不对都是 401。"""
        try:
            payload = decode_token(raw, secret=self._secret, kind=kind)
        except TokenError as exc:
            raise UnauthorizedError(str(exc)) from exc

        try:
            user_id = uuid.UUID(payload.subject)
        except ValueError as exc:
            raise UnauthorizedError("令牌内容不可解析") from exc

        user = await self._users.find_by_id(user_id)
        if user is None or not user.active or user.token_version != payload.token_version:
            # 冻结、删除、改过版本号 —— 旧令牌一律作废
            raise UnauthorizedError("账号已失效，请重新登录")

        return await self._build_principal(user)

    async def refresh(self, raw: str) -> tuple[Principal, str]:
        """用 refresh 换一张新的 access。**不重签 refresh** ——
        `token_version` 已经覆盖了"旧凭证立即失效"，再叠一层 rotation 只会更难调。"""
        principal = await self.principal_from_token(raw, kind="refresh")
        user = await self._users.find_by_id(principal.id)
        if user is None:  # pragma: no cover - principal 刚校验过，理论上到不了
            raise UnauthorizedError("账号已失效，请重新登录")
        return principal, self._sign(user, kind="access", ttl=ACCESS_TTL_SECONDS)

    # ---------------------------------------------------------------- 内部

    def _sign(self, user: UserView, *, kind: TokenKind, ttl: int) -> str:
        return create_token(
            subject=str(user.id),
            token_version=user.token_version,
            kind=kind,
            secret=self._secret,
            ttl_seconds=ttl,
        )

    async def _build_principal(self, user: UserView) -> Principal:
        roles: Sequence[str] = await self._users.roles_of(user.id)
        # 只留认识的角色：库里万一多出一条没人认得的记录，它不该换来任何权限
        known = tuple(sorted(role for role in roles if role in ALL_ROLES))
        return Principal(
            id=user.id,
            username=user.username,
            full_name=user.full_name,
            department_id=user.department_id,
            roles=known,
        )
