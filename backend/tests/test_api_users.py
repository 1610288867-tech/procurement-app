"""建号接口（M16 / 16.1）。

四条被验收项点名的行为：

    ① `POST /api/v1/admin/users` 建出**能登录**的账号
       （"能登录"才是"哈希与登录同一套"的证据 —— 只看 201 说明不了这件事）
    ② 用户名撞车 → 409（唯一约束，不是"先查再插"）
    ③ 非 ADMIN → 403（路由组整体 `require_roles(ROLE_ADMIN)`）
    ④ 口令太短 / 角色不认识 / 部门不存在 → 422（形状问题不该变成 500）

新建的账号由本文件的清理夹具按用户名前缀删掉：`user_factory` 只清它自己造的账号，
而这里造的是**被接口创建**的账号，它不知道。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from app.database import SessionFactory
from app.domain.permissions import ROLE_ADMIN, ROLE_PROCUREMENT, ROLE_REQUESTER
from app.infrastructure.records.auth import UserRecord, UserRoleRecord
from app.infrastructure.repositories.user_repo import UserRepository
from app.main import app
from tests.conftest import TEST_PASSWORD, Account, login_as
from tests.test_api_approvals import world as _approvals_world  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture(name="world")
async def _world_fixture(_approvals_world) -> AsyncIterator:  # noqa: F811
    """复用审批测试的 `world` 夹具，注册成本模块的 `world`（D5 守卫用例用）。"""
    yield _approvals_world

#: 本文件造的用户名前缀。清理只认它 —— 碰不到任何真实账号。
PREFIX = "t16-user-"


@pytest.fixture
async def created_usernames() -> AsyncIterator[list[str]]:
    """记录用例建出来的用户名，结束时连角色一起删。"""
    names: list[str] = []
    try:
        yield names
    finally:
        if names:
            async with SessionFactory() as session:
                ids = select(UserRecord.id).where(UserRecord.username.in_(names))
                await session.execute(
                    delete(UserRoleRecord).where(UserRoleRecord.user_id.in_(ids))
                )
                await session.execute(delete(UserRecord).where(UserRecord.username.in_(names)))
                await session.commit()


def _payload(
    *, username: str | None = None, roles: list[str] | None = None, **overrides
) -> dict:
    body = {
        "username": username or f"{PREFIX}{uuid.uuid4().hex[:8]}",
        "password": TEST_PASSWORD,
        "full_name": "建号用例账号",
        "roles": roles or [ROLE_PROCUREMENT],
        "department_id": None,
    }
    body.update(overrides)
    return body


async def test_admin_creates_account_and_it_can_log_in(
    admin_client: AsyncClient, created_usernames: list[str]
) -> None:
    """建号 → 201；再用这个号登录 → 200。"""
    body = _payload(roles=[ROLE_PROCUREMENT, ROLE_REQUESTER])
    created_usernames.append(body["username"])

    response = await admin_client.post("/api/v1/admin/users", json=body)
    assert response.status_code == 201, response.text
    created = response.json()

    assert created["username"] == body["username"].lower()
    assert created["roles"] == [ROLE_PROCUREMENT, ROLE_REQUESTER]
    assert created["active"] is True
    # 响应里不许出现任何口令/哈希字段
    assert not any("password" in key or "hash" in key for key in created)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        await login_as(
            http,
            Account(
                id=uuid.UUID(created["id"]),
                username=created["username"],
                password=TEST_PASSWORD,
                roles=created["roles"],
            ),
        )


async def test_duplicate_username_is_409(
    admin_client: AsyncClient, created_usernames: list[str]
) -> None:
    body = _payload()
    created_usernames.append(body["username"])

    first = await admin_client.post("/api/v1/admin/users", json=body)
    assert first.status_code == 201, first.text

    second = await admin_client.post("/api/v1/admin/users", json=body)
    assert second.status_code == 409, second.text
    assert second.json()["error"]["code"] == "CONFLICT"


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"password": "short"}, None),  # Pydantic 的 422，错误体不带业务 code
        ({"roles": ["NOT_A_ROLE"]}, None),
        ({"department_id": str(uuid.uuid4())}, "INVALID_DEPARTMENT"),
    ],
)
async def test_bad_shape_is_422(
    admin_client: AsyncClient,
    created_usernames: list[str],
    overrides: dict,
    code: str | None,
) -> None:
    body = _payload(**overrides)
    created_usernames.append(body["username"])

    response = await admin_client.post("/api/v1/admin/users", json=body)
    assert response.status_code == 422, response.text
    if code is not None:
        assert response.json()["error"]["code"] == code


async def test_non_admin_cannot_create_users(user_factory) -> None:
    """普通账号 → 403（不是 404：他知道有这个接口，只是不许用）。"""
    account = await user_factory(roles=[ROLE_REQUESTER])
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        await login_as(http, account)
        response = await http.post("/api/v1/admin/users", json=_payload())
    assert response.status_code == 403, response.text


async def test_admin_role_can_be_granted_and_is_reported(
    admin_client: AsyncClient, created_usernames: list[str]
) -> None:
    """ADMIN 也是能被授予的角色（种子账号之外，必须还有一条造管理员的路径）。"""
    body = _payload(roles=[ROLE_ADMIN])
    created_usernames.append(body["username"])

    response = await admin_client.post("/api/v1/admin/users", json=body)
    assert response.status_code == 201, response.text
    assert response.json()["roles"] == [ROLE_ADMIN]
    assert ROLE_ADMIN == "ADMIN"


# ---------------------------------------- 账号生命周期（审查添加项 2，2026-12-22）


async def test_admin_can_list_and_search_accounts(
    admin_client: AsyncClient, created_usernames: list[str]
) -> None:
    """列表 + 用户名/姓名包含匹配。"""
    body = _payload(full_name="生命周期查找测试")
    created_usernames.append(body["username"])
    await admin_client.post("/api/v1/admin/users", json=body)

    listed = await admin_client.get(
        f"/api/v1/admin/users?q={body['username']}&limit=50"
    )
    assert listed.status_code == 200, listed.text
    page = listed.json()
    assert page["total"] >= 1
    row = next(item for item in page["items"] if item["username"] == body["username"])
    assert row["roles"] == [ROLE_PROCUREMENT]
    assert row["active"] is True

    by_name = await admin_client.get("/api/v1/admin/users?q=生命周期查找")
    assert any(
        item["username"] == body["username"] for item in by_name.json()["items"]
    ), "姓名也能搜到"


async def test_admin_can_disable_and_enable_account(
    admin_client: AsyncClient, created_usernames: list[str]
) -> None:
    """停用 → 旧令牌立刻失效；解冻 → 能重新登录。"""
    body = _payload()
    created_usernames.append(body["username"])
    created = (await admin_client.post("/api/v1/admin/users", json=body)).json()

    # 先用它登录拿一个有效会话
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        login = await http.post(
            "/api/v1/auth/login",
            json={"username": body["username"], "password": body["password"]},
        )
        assert login.status_code == 200, login.text

        disabled = await admin_client.post(
            f"/api/v1/admin/users/{created['id']}/disable"
        )
        assert disabled.status_code == 200, disabled.text
        assert disabled.json()["active"] is False

        # 旧 access 令牌当场失效
        me = await http.get("/api/v1/auth/me")
        assert me.status_code == 401, "停用后旧令牌必须立刻失效"

    enabled = await admin_client.post(f"/api/v1/admin/users/{created['id']}/enable")
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["active"] is True

    async with AsyncClient(transport=transport, base_url="http://test") as http:
        again = await http.post(
            "/api/v1/auth/login",
            json={"username": body["username"], "password": body["password"]},
        )
        assert again.status_code == 200, "解冻后能重新登录"


async def test_admin_cannot_disable_self(admin_client: AsyncClient) -> None:
    """对自己执行停用/重置 → 409（会当场断掉管理员自己的会话）。"""
    me = (await admin_client.get("/api/v1/auth/me")).json()
    refused = await admin_client.post(f"/api/v1/admin/users/{me['id']}/disable")
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "SELF_ACCOUNT_ACTION"

    reset = await admin_client.post(
        f"/api/v1/admin/users/{me['id']}/reset-password",
        json={"password": "another-pass-123"},
    )
    assert reset.status_code == 409, reset.text


async def test_admin_can_update_roles_and_reset_password(
    admin_client: AsyncClient, created_usernames: list[str]
) -> None:
    """改角色（整体替换）+ 重置口令：新口令能登录、旧口令不行。"""
    body = _payload(roles=[ROLE_REQUESTER])
    created_usernames.append(body["username"])
    created = (await admin_client.post("/api/v1/admin/users", json=body)).json()
    old_password = body["password"]

    patched = await admin_client.patch(
        f"/api/v1/admin/users/{created['id']}",
        json={"roles": [ROLE_PROCUREMENT, ROLE_REQUESTER], "full_name": "改过名的人"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["roles"] == [ROLE_PROCUREMENT, ROLE_REQUESTER]
    assert patched.json()["full_name"] == "改过名的人"

    bad_roles = await admin_client.patch(
        f"/api/v1/admin/users/{created['id']}", json={"roles": ["NO_SUCH_ROLE"]}
    )
    assert bad_roles.status_code == 422, bad_roles.text

    new_password = "reset-pass-2026"
    reset = await admin_client.post(
        f"/api/v1/admin/users/{created['id']}/reset-password",
        json={"password": new_password},
    )
    assert reset.status_code == 200, reset.text

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        old_login = await http.post(
            "/api/v1/auth/login",
            json={"username": body["username"], "password": old_password},
        )
        assert old_login.status_code == 401, "旧口令必须已经登不上"
        new_login = await http.post(
            "/api/v1/auth/login",
            json={"username": body["username"], "password": new_password},
        )
        assert new_login.status_code == 200, "新口令能登录"


# ============================ 编辑本人与最后管理员（D3 / 审查 1.7，2026-12-22） ============================


async def _disable_other_active_admins(*keep_user_ids: uuid.UUID) -> list[uuid.UUID]:
    """临时停用**指定账号之外**的活跃 ADMIN，返回要恢复的账号 id 列表。

    测试库里有种子 `admin` 与 2026-10 留下的 `t17-admin-*` 历史账号
    （都不在本用例的清理范围里），"最后一名管理员"的前提靠临时停用它们
    来构造；调用方必须在 finally 里恢复，测试失败也不会留下停用状态。
    """
    async with SessionFactory() as session:
        repo = UserRepository(session)
        users, _total = await repo.list_users(limit=100)
        targets: list[uuid.UUID] = []
        for user in users:
            if not user.active or user.id in keep_user_ids:
                continue
            if ROLE_ADMIN in await repo.roles_of(user.id):
                targets.append(user.id)
        for user_id in targets:
            await repo.set_active(user_id, active=False)
        await session.commit()
        return targets


async def _restore_accounts(user_ids: list[uuid.UUID]) -> None:
    if not user_ids:
        return
    async with SessionFactory() as session:
        repo = UserRepository(session)
        for user_id in user_ids:
            await repo.set_active(user_id, active=True)
        await session.commit()


async def test_admin_can_edit_own_name_but_not_drop_last_admin_role(
    admin_client: AsyncClient,
) -> None:
    """D3=A：管理员可编辑本人（改姓名 200）；把自己从唯一 ADMIN 降下去 → 409。

    修复前：PATCH 没收 actor，本人编辑与"最后管理员"都没有守卫 ——
    最后一名管理员一个请求就能把系统变成没人管。
    """
    me = (await admin_client.get("/api/v1/auth/me")).json()
    suspended = await _disable_other_active_admins(uuid.UUID(me["id"]))
    try:
        listed = (await admin_client.get("/api/v1/admin/users?limit=100")).json()
        active_admins = [
            row
            for row in listed["items"]
            if row["active"] and ROLE_ADMIN in row["roles"]
        ]
        assert len(active_admins) == 1, "前提：此刻只有本用例的管理员一名活跃 ADMIN"
        assert me["id"] == active_admins[0]["id"]

        renamed = await admin_client.patch(
            f"/api/v1/admin/users/{me['id']}", json={"full_name": "管理员自改姓名"}
        )
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["full_name"] == "管理员自改姓名"

        refused = await admin_client.patch(
            f"/api/v1/admin/users/{me['id']}",
            json={"roles": [ROLE_REQUESTER]},
        )
        assert refused.status_code == 409, refused.text
        assert refused.json()["error"]["code"] == "LAST_ACTIVE_ADMIN"

        # 角色没被改动（拒绝路径无副作用）
        listed = (await admin_client.get("/api/v1/admin/users?limit=100")).json()
        after = next(row for row in listed["items"] if row["id"] == me["id"])
        assert ROLE_ADMIN in after["roles"]
    finally:
        await _restore_accounts(suspended)


async def test_admin_can_demote_self_when_another_admin_remains(
    admin_client: AsyncClient, user_factory
) -> None:
    """第二名活跃 ADMIN 存在时，管理员降级自己 → 200（D3 允许本人编辑）。"""
    second = await user_factory(roles=[ROLE_ADMIN])
    second_client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    await login_as(second_client, second)
    me = (await admin_client.get("/api/v1/auth/me")).json()

    demoted = await admin_client.patch(
        f"/api/v1/admin/users/{me['id']}",
        json={"roles": [ROLE_PROCUREMENT]},
    )
    assert demoted.status_code == 200, demoted.text
    assert ROLE_ADMIN not in demoted.json()["roles"]

    # 降级后本人已无 ADMIN（权限按库里的当前角色算，不是旧令牌）：
    # 还原要由另一名管理员执行 —— 这本身就是守卫生效的证据。
    restored = await second_client.patch(
        f"/api/v1/admin/users/{me['id']}",
        json={"roles": [ROLE_ADMIN]},
    )
    assert restored.status_code == 200, restored.text
    assert ROLE_ADMIN in restored.json()["roles"]
    await second_client.aclose()


async def test_concurrent_mutual_demotion_keeps_at_least_one_admin(
    admin_client: AsyncClient, user_factory
) -> None:
    """两个管理员并发互降：数据库守卫保证**至少剩一名**活跃 ADMIN。

    只在"写后数一遍"的话，两个事务都能读到对方未提交前的旧行，
    最后一名会被双双降级（写偏斜）—— 这条用例靠 FOR UPDATE 行锁串行化。
    """
    second = await user_factory(roles=[ROLE_ADMIN])
    second_client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    await login_as(second_client, second)

    me = (await admin_client.get("/api/v1/auth/me")).json()
    other = (await second_client.get("/api/v1/auth/me")).json()
    suspended = await _disable_other_active_admins(
        uuid.UUID(me["id"]), uuid.UUID(other["id"])
    )
    try:
        demote_a = admin_client.patch(
            f"/api/v1/admin/users/{me['id']}",
            json={"roles": [ROLE_REQUESTER]},
        )
        demote_b = second_client.patch(
            f"/api/v1/admin/users/{other['id']}",
            json={"roles": [ROLE_REQUESTER]},
        )
        first, second_response = await asyncio.gather(demote_a, demote_b)
    finally:
        await second_client.aclose()
        await _restore_accounts(suspended)

    codes = sorted([first.status_code, second_response.status_code])
    assert codes == [200, 409], (first.text, second_response.text)
    denied = first if first.status_code == 409 else second_response
    assert denied.json()["error"]["code"] == "LAST_ACTIVE_ADMIN"

    # 至少还剩一名活跃 ADMIN（直接查库：胜出的客户端可能已被降级，无权再调接口）
    async with SessionFactory() as session:
        assert await UserRepository(session).count_active_admins() >= 1


# ============================ 2A.5 显式 null 清空部门 / D5 待办守卫（2026-12-22） ============================


async def test_patch_department_explicit_null_clears_but_missing_leaves_it(
    admin_client: AsyncClient, created_usernames: list[str]
) -> None:
    """2A.5（2026-12-22）：PATCH 不带 department_id 不动；显式 null 真正清空。

    修复前两者共用一个 None，「无部门」选项发出去的 null 被当成"没传"。
    """
    created = (
        await admin_client.post(
            "/api/v1/admin/users",
            json=_payload(roles=[ROLE_REQUESTER]),
        )
    ).json()
    created_usernames.append(created["username"])
    user_id = created["id"]

    departments = (await admin_client.get("/api/v1/departments")).json()
    assert departments, "种子库至少有一个部门"
    dept_id = departments[0]["id"]

    assigned = await admin_client.patch(
        f"/api/v1/admin/users/{user_id}", json={"department_id": dept_id}
    )
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["department_id"] == dept_id

    # 不带 department_id：部门保持不动
    untouched = await admin_client.patch(
        f"/api/v1/admin/users/{user_id}", json={"full_name": "只改姓名"}
    )
    assert untouched.status_code == 200, untouched.text
    assert untouched.json()["department_id"] == dept_id

    # 显式 null：真正清空
    cleared = await admin_client.patch(
        f"/api/v1/admin/users/{user_id}",
        json={"department_id": None},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["department_id"] is None


async def test_disable_blocked_while_pending_todos_exist(admin_client: AsyncClient, world) -> None:
    """D5（2026-12-22 拍板）：名下有待办（会签指派 + 角色级唯一候选）→ 409 附数量。

    转办功能未立项（DECISIONS"不做"范围），只能先办完再动账号；
    待办清掉（审批通过）之后停用恢复正常。
    清理走 `tests.test_api_approvals.world` 夹具（部门/账号/申请统一按外键序删）。
    """
    from tests.conftest import create_budget
    from tests.test_api_approvals import _code

    # 两个品类：SINGLE（角色级候选，未指派）与 ALL（会签，直接指派给唯一持有人）
    single_category = (
        await admin_client.post(
            "/api/v1/admin/categories",
            json={
                "name": "守卫单品类",
                "code": _code("TCAT"),
                "approval_policy": {
                    "steps": [
                        {
                            "order": 10,
                            "role": "DEPT_MANAGER",
                            "mode": "SINGLE",
                            "when": {"gte": ["amount_fen", 0]},
                        }
                    ]
                },
            },
        )
    ).json()
    all_category = (
        await admin_client.post(
            "/api/v1/admin/categories",
            json={
                "name": "守卫会签品类",
                "code": _code("TCAT"),
                "approval_policy": {
                    "steps": [
                        {
                            "order": 10,
                            "role": "DEPT_MANAGER",
                            "mode": "ALL",
                            "when": {"gte": ["amount_fen", 0]},
                        }
                    ]
                },
            },
        )
    ).json()
    for category in (single_category, all_category):
        world.categories.append(uuid.UUID(category["id"]))
        budget = await create_budget(
            admin_client,
            department_id=world.department["id"],
            category_id=category["id"],
        )
        world.budgets.append(uuid.UUID(budget["id"]))

    submitted_ids: list[uuid.UUID] = []
    for category in (single_category, all_category):
        submitted = await _submit_guard_request(
            world.requester, category["id"], f"待办守卫-{category['name']}"
        )
        submitted_ids.append(uuid.UUID(submitted["id"]))
        world.requests.append(submitted_ids[-1])

    # world 里只有一位 DEPT_MANAGER：名下压着两张当前级待办（一张角色级、一张会签指派）
    refused = await admin_client.post(
        f"/api/v1/admin/users/{world.manager_account.id}/disable"
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "ACCOUNT_HAS_PENDING_TODOS"
    message = refused.json()["error"]["message"]
    assert "1 条直接指派" in message, message
    assert "只有他能办" in message, message

    # 经理把两张都批掉 → 待办清空 → 停用恢复
    todo = (await world.manager.get("/api/v1/approvals/tasks")).json()
    for item in todo["items"]:
        approved = await world.manager.post(
            f"/api/v1/approvals/tasks/{item['task']['id']}/approve",
            json={"version": item["task"]["version"]},
        )
        assert approved.status_code == 200, approved.text

    enabled = await admin_client.post(
        f"/api/v1/admin/users/{world.manager_account.id}/disable"
    )
    assert enabled.status_code == 200, enabled.text


async def _submit_guard_request(client: AsyncClient, category_id: str, title: str) -> dict:
    """建草稿 → 填一行明细 → 提交（与 test_api_approvals._submit 同形，避免循环依赖）。"""
    draft = await client.post(
        "/api/v1/requests", json={"category_id": category_id, "title": title}
    )
    assert draft.status_code == 201, draft.text
    body = draft.json()
    items = await client.put(
        f"/api/v1/requests/{body['id']}/items",
        json={
            "version": body["version"],
            "items": [{"name": "物资", "quantity": 1, "unit": "件", "unit_price_fen": 1_000}],
        },
    )
    assert items.status_code == 200, items.text
    submitted = await client.post(
        f"/api/v1/requests/{body['id']}/submit",
        json={"version": items.json()["version"]},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert submitted.status_code == 200, submitted.text
    return submitted.json()
