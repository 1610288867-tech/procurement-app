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
