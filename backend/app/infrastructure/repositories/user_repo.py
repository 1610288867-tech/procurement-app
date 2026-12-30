"""账号与角色的数据访问（M3）。

纪律同其他仓库：**只 flush()，不 commit()** —— 事务边界在用例层。
`freeze` 用条件更新（`active` 一起进 WHERE），不是"先查再写"。
"""

import uuid
from collections.abc import Collection, Sequence
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.permissions import ROLE_ADMIN
from app.errors import ConflictError
from app.infrastructure.records.auth import UserRecord, UserRoleRecord


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def find_by_username(self, username: str) -> UserRecord | None:
        return (
            await self.session.scalars(
                select(UserRecord).where(UserRecord.username == username)
            )
        ).one_or_none()

    async def find_by_id(self, user_id: Any) -> UserRecord | None:
        return await self.session.get(UserRecord, user_id)

    async def roles_of(self, user_id: Any) -> list[str]:
        roles = await self.session.scalars(
            select(UserRoleRecord.role).where(UserRoleRecord.user_id == user_id)
        )
        return list(roles.all())

    async def names_of(self, user_ids: Sequence[Any]) -> dict[Any, str]:
        """一批账号的姓名（审批视图显示"谁批的"，一次查询防 N+1）。"""
        if not user_ids:
            return {}
        rows = await self.session.execute(
            select(UserRecord.id, UserRecord.full_name).where(
                UserRecord.id.in_(list(user_ids))
            )
        )
        return {user_id: full_name for user_id, full_name in rows}

    async def find_by_role(
        self,
        role: str,
        *,
        department_ids: Collection[uuid.UUID] | None = None,
    ) -> list[UserRecord]:
        """按角色找**可用**的审批候选人（M6）。

        `department_ids` 给了就限定在这些部门里；不给则是全局。

        ============================ 为什么要区分这两种 ============================
        `DEPT_MANAGER` / `DEPT_HEAD` 只能审**本部门（含子部门）**的单子 ——
        不限定的话，A 部门主管能审 B 部门的申请，而这是预算与职责的双重错位；
        `PROCUREMENT` / `FINANCE` / `GM` 的职责本来就是跨部门，必须全局找。

        条件里带 `active.is_(True)`：冻结的账号不该出现在候选人里 ——
        给他派任务等于让申请卡在一个不会有人处理的人手上。
        """
        statement = (
            select(UserRecord)
            .join(UserRoleRecord, UserRoleRecord.user_id == UserRecord.id)
            .where(UserRoleRecord.role == role, UserRecord.active.is_(True))
            # 第二排序键不能省：同一事务里建的账号 `created_at` 完全相同
            # （PostgreSQL 的 now() 是**事务开始时间**），只按时间排会得到不确定的顺序，
            # 于是"这一级派给谁"在测试里时对时错 —— M6 在事件排序上踩过同一个坑。
            .order_by(UserRecord.created_at, UserRecord.id)
        )
        if department_ids is not None:
            statement = statement.where(UserRecord.department_id.in_(department_ids))
        return list((await self.session.scalars(statement)).all())

    async def create_user(
        self,
        *,
        username: str,
        password_hash: str,
        full_name: str,
        department_id: uuid.UUID | None = None,
    ) -> UserRecord:
        """重名交给数据库唯一约束判定，不做"先查再插"。"""
        record = UserRecord(
            username=username,
            password_hash=password_hash,
            full_name=full_name,
            department_id=department_id,
        )
        self.session.add(record)
        try:
            await self.session.flush()
        except IntegrityError as exc:
            raise ConflictError(f"用户名已存在：{username}") from exc
        return record

    async def add_role(self, *, user_id: uuid.UUID, role: str) -> None:
        self.session.add(UserRoleRecord(user_id=user_id, role=role))
        try:
            await self.session.flush()
        except IntegrityError as exc:
            raise ConflictError(f"该用户已经有角色 {role}") from exc

    async def freeze(self, user_id: uuid.UUID) -> bool:
        """冻结账号：`active=False` 并且 `token_version += 1`。

        两件事必须在同一条 UPDATE 里：少了后半句，冻结之前签发的令牌还能用
        到它自己过期为止（最长 7 天）。条件更新保证重复冻结不会把版本号
        越加越大，也保证它和并发解冻不会互相覆盖。
        """
        statement = (
            update(UserRecord)
            .where(UserRecord.id == user_id, UserRecord.active.is_(True))
            .values(active=False, token_version=UserRecord.token_version + 1)
            .returning(UserRecord.id)
            .execution_options(synchronize_session=False)
        )
        result = await self.session.execute(statement)
        return result.scalar_one_or_none() is not None

    # ---------------------------------------- 账号生命周期（审查添加项 2）

    async def list_users(
        self,
        *,
        q: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[UserRecord], int]:
        """账号列表（管理员）：用户名或姓名包含匹配 + 分页，姓名序稳定输出。"""
        filters = []
        if q:
            like = f"%{q.strip()}%"
            filters.append(
                UserRecord.username.ilike(like) | UserRecord.full_name.ilike(like)
            )
        total = int(
            (
                await self.session.scalars(
                    select(func.count()).select_from(UserRecord).where(*filters)
                )
            ).one()
        )
        rows = (
            await self.session.scalars(
                select(UserRecord)
                .where(*filters)
                .order_by(UserRecord.username, UserRecord.id)
                .limit(max(1, min(limit, 200)))
                .offset(max(0, offset))
            )
        ).all()
        return list(rows), total

    async def set_active(self, user_id: uuid.UUID, *, active: bool) -> bool:
        """启/停账号（条件更新 + `token_version` 自增一次）。

        两个方向都把令牌版本 +1：停用让旧令牌立刻失效（同 `freeze`），
        解冻也让版本前进 —— 解冻前发的令牌（若有）不该复活。
        已是目标状态的行 0 行受影响（幂等），返回 False 由调用方定语义。
        """
        statement = (
            update(UserRecord)
            .where(UserRecord.id == user_id, UserRecord.active.is_not(active))
            .values(active=active, token_version=UserRecord.token_version + 1)
            .returning(UserRecord.id)
            .execution_options(synchronize_session=False)
        )
        result = await self.session.execute(statement)
        return result.scalar_one_or_none() is not None

    async def set_password_hash(self, user_id: uuid.UUID, password_hash: str) -> bool:
        """重置口令并让**全部旧令牌立刻失效**（版本 +1，条件更新）。"""
        statement = (
            update(UserRecord)
            .where(UserRecord.id == user_id)
            .values(password_hash=password_hash, token_version=UserRecord.token_version + 1)
            .returning(UserRecord.id)
            .execution_options(synchronize_session=False)
        )
        result = await self.session.execute(statement)
        return result.scalar_one_or_none() is not None

    async def set_department(self, user_id: uuid.UUID, department_id: uuid.UUID | None) -> None:
        statement = (
            update(UserRecord)
            .where(UserRecord.id == user_id)
            .values(department_id=department_id)
            .execution_options(synchronize_session=False)
        )
        await self.session.execute(statement)

    async def set_full_name(self, user_id: uuid.UUID, full_name: str) -> None:
        statement = (
            update(UserRecord)
            .where(UserRecord.id == user_id)
            .values(full_name=full_name)
            .execution_options(synchronize_session=False)
        )
        await self.session.execute(statement)

    async def replace_roles(self, user_id: uuid.UUID, roles: Sequence[str]) -> None:
        """整体替换角色（先删后插）。调用方负责形状校验与非空。"""
        await self.session.execute(
            delete(UserRoleRecord).where(UserRoleRecord.user_id == user_id)
        )
        for role in roles:
            self.session.add(UserRoleRecord(user_id=user_id, role=role))
        await self.session.flush()

    async def lock_active_admins(self) -> None:
        """锁住**全部活跃 ADMIN** 的账号行（`FOR UPDATE`，锁 users 行）。

        "最后一个管理员"的判定必须串行（2026-12-22 审查 1.7）：两个管理员
        并发互降时，如果各自"改完再数一遍"，两个事务都能看到对方未提交前的
        旧角色行，最后一名会被双双降级。先锁住管理员集合再改，并发者会在
        锁上排队；拿到锁时先到者已提交，后者重新计数即可看到真实的剩余数。
        """
        statement = (
            select(UserRecord.id)
            .join(UserRoleRecord, UserRoleRecord.user_id == UserRecord.id)
            .where(UserRoleRecord.role == ROLE_ADMIN, UserRecord.active.is_(True))
            .with_for_update(of=UserRecord)
        )
        await self.session.execute(statement)

    async def count_active_admins(self, *, exclude_user_id: Any = None) -> int:
        """当前活跃 ADMIN 账号数；`exclude_user_id` 用于"这次改动之外还剩几个"。"""
        statement = (
            select(func.count())
            .select_from(UserRecord)
            .join(UserRoleRecord, UserRoleRecord.user_id == UserRecord.id)
            .where(UserRoleRecord.role == ROLE_ADMIN, UserRecord.active.is_(True))
        )
        if exclude_user_id is not None:
            statement = statement.where(UserRecord.id != exclude_user_id)
        return int((await self.session.scalars(statement)).one())
