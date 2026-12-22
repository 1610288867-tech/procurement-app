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

from app.application.coordinators.audit import AuditTrail
from app.application.ports import UnitOfWork, UserRepositoryPort, UserView
from app.domain.permissions import ALL_ROLES, Visibility, resolve_visibility
from app.errors import BusinessError, TooManyAttemptsError, UnauthorizedError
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
    ) -> None:
        self._users = users
        self._uow = uow
        self._secret = secret
        self._throttle = throttle
        # 审计（批次 A2）：只有管理员建号接口会注入。登录/刷新不写。
        self._audit = audit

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
                raise TooManyAttemptsError()

        user = await self._users.find_by_username(key)
        # Argon2 是 CPU 密集的慢哈希：在事件循环上同步跑，一次登录就能把
        # 整个服务的响应拖住（未登录可持续占用事件循环 —— 同一轮审查点名）。
        # 挪进线程池，事件循环不被阻塞。
        password_ok = user is not None and user.active and await asyncio.to_thread(
            verify_password, password, user.password_hash
        )
        if locked and not password_ok:
            raise TooManyAttemptsError()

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
