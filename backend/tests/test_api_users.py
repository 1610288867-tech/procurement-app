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

import uuid
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from app.database import SessionFactory
from app.domain.permissions import ROLE_ADMIN, ROLE_PROCUREMENT, ROLE_REQUESTER
from app.infrastructure.records.auth import UserRecord, UserRoleRecord
from app.main import app
from tests.conftest import TEST_PASSWORD, Account, login_as

pytestmark = pytest.mark.integration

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
