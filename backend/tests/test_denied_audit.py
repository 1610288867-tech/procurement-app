"""M14.1：被拒尝试必须留痕。

这条用例撞的是 RISKS「真债」里那句"越权 403 / 越级 403 / 无权不留痕"。
留痕的价值全在**事后能不能回答三个问题**：谁、什么时候、想动什么。
所以断言不只看"有没有一行"，而是把这三样都对上。
"""

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select

from app.database import SessionFactory
from app.domain.permissions import ROLE_REQUESTER
from app.infrastructure.records.audit import DeniedAttemptRecord
from tests.conftest import Account, UserFactory, login_as

pytestmark = pytest.mark.integration


async def _denied_rows_for(request_id: str) -> list[DeniedAttemptRecord]:
    async with SessionFactory() as session:
        return list(
            (
                await session.execute(
                    select(DeniedAttemptRecord).where(
                        DeniedAttemptRecord.request_id == request_id
                    )
                )
            )
            .scalars()
            .all()
        )


@pytest.mark.anyio
async def test_403_leaves_an_audited_denial(
    client: AsyncClient, user_factory: UserFactory
) -> None:
    """普通申请人打管理员接口 → 403，且库里留下一条带 actor 与原因的记录。"""
    account: Account = await user_factory(roles=[ROLE_REQUESTER])
    await login_as(client, account)

    response = await client.get("/api/v1/admin/categories")
    assert response.status_code == 403, response.text
    request_id = response.headers["X-Request-Id"]

    try:
        rows = await _denied_rows_for(request_id)
        assert len(rows) == 1, f"应当恰好留一条痕，实际 {len(rows)} 条"
        row = rows[0]
        assert row.actor_id == account.id, "留痕必须能指回是谁"
        assert row.actor_role == ROLE_REQUESTER
        assert row.method == "GET"
        assert row.path == "/api/v1/admin/categories"
        assert row.status_code == 403
        assert row.code == "FORBIDDEN"
        assert "ADMIN" in row.detail, f"原因要能看懂他缺什么角色：{row.detail}"
        assert row.occurred_at is not None
    finally:
        async with SessionFactory() as session:
            await session.execute(
                delete(DeniedAttemptRecord).where(
                    DeniedAttemptRecord.request_id == request_id
                )
            )
            await session.commit()


@pytest.mark.anyio
async def test_404_is_not_audited_as_denied(
    client: AsyncClient, user_factory: UserFactory
) -> None:
    """不在可见范围内的查询返回 404，**不**进留痕表。

    理由：404 在本项目里同时表示"不存在"与"不在你可见范围内"，
    两者无法区分。若 404 也留痕，"id 打错一位"会与"试探别人的单"
    在表里长得一模一样，噪声淹掉信号（见 records/audit.py 文件头）。
    """
    account: Account = await user_factory(roles=[ROLE_REQUESTER])
    await login_as(client, account)

    response = await client.get(f"/api/v1/requests/{uuid.uuid4()}")
    assert response.status_code == 404, response.text
    request_id = response.headers["X-Request-Id"]

    rows = await _denied_rows_for(request_id)
    assert rows == [], "404 不该进留痕表"


# ---------------------------------------- 被拒留痕查看面（审查添加项 3，2026-12-22）


@pytest.mark.anyio
async def test_denied_attempts_are_readable_by_admin(
    admin_client: AsyncClient, client: AsyncClient, user_factory: UserFactory
) -> None:
    """403 留痕之后，管理员能从只读端点把它查回来（写与读闭环）。"""
    account: Account = await user_factory(roles=[ROLE_REQUESTER])
    await login_as(client, account)
    response = await client.get("/api/v1/admin/categories")
    assert response.status_code == 403, response.text
    request_id = response.headers["X-Request-Id"]

    try:
        listed = await admin_client.get(
            f"/api/v1/admin/audit/denied?actor={account.id}&limit=50"
        )
        assert listed.status_code == 200, listed.text
        page = listed.json()
        row = next(
            (item for item in page["items"] if item["request_id"] == request_id),
            None,
        )
        assert row is not None, "刚才那次 403 必须能查回来"
        assert row["path"] == "/api/v1/admin/categories"
        assert row["code"] == "FORBIDDEN"
        assert row["status_code"] == 403
        assert row["detail"], "原因（缺什么角色）要带出来"

        # 按路径片段筛
        by_path = await admin_client.get(
            "/api/v1/admin/audit/denied?path=/admin/categories&limit=50"
        )
        assert any(
            item["request_id"] == request_id for item in by_path.json()["items"]
        )
    finally:
        async with SessionFactory() as session:
            await session.execute(
                delete(DeniedAttemptRecord).where(
                    DeniedAttemptRecord.request_id == request_id
                )
            )
            await session.commit()


@pytest.mark.anyio
async def test_denied_attempts_are_admin_only(client: AsyncClient, user_factory: UserFactory) -> None:
    """非管理员打被拒留痕端点 → 403（这本身也会留一条痕）。"""
    account: Account = await user_factory(roles=[ROLE_REQUESTER])
    await login_as(client, account)
    response = await client.get("/api/v1/admin/audit/denied")
    assert response.status_code == 403, response.text
    request_id = response.headers["X-Request-Id"]
    async with SessionFactory() as session:
        await session.execute(
            delete(DeniedAttemptRecord).where(
                DeniedAttemptRecord.request_id == request_id
            )
        )
        await session.commit()

