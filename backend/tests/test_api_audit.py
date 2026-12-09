"""批次 A2：管理动作审计的集成测试。

只覆盖两条最要紧的性质：

1. **成功的管理动作一定留下 before/after**（品类创建 + 策略修改）；
2. **普通账号读不到审计**（整组 `ADMIN`）。

写失败不写审计、以及与业务同事务这两条，由协调者的调用顺序保证；
这里的 API 用例只能从外部看到"成功时有记录"。
"""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import delete

from app.database import SessionFactory
from app.infrastructure.records.audit import AuditLogRecord
from app.infrastructure.records.auth import UserRecord, UserRoleRecord
from app.infrastructure.records.catalog import PurchaseCategoryRecord

pytestmark = pytest.mark.integration


VALID_POLICY = {
    "steps": [
        {"order": 10, "role": "DEPT_MANAGER", "when": {"gte": ["amount_fen", 0]}},
        {"order": 20, "role": "DEPT_HEAD", "when": {"gte": ["amount_fen", 100_000]}},
    ]
}


async def _purge(category_id: uuid.UUID) -> None:
    async with SessionFactory() as session:
        await session.execute(
            delete(AuditLogRecord).where(AuditLogRecord.target_id == str(category_id))
        )
        await session.execute(
            delete(PurchaseCategoryRecord).where(
                PurchaseCategoryRecord.id == category_id
            )
        )
        await session.commit()


async def test_category_create_and_policy_update_are_audited(
    admin_client: AsyncClient,
) -> None:
    code = f"TCAT-AUDIT-{uuid.uuid4().hex[:8].upper()}"
    response = await admin_client.post(
        "/api/v1/admin/categories",
        json={
            "name": "审计测试品类",
            "code": code,
            "form_schema": {"type": "object"},
            "approval_policy": VALID_POLICY,
        },
    )
    assert response.status_code == 201, response.text
    category = response.json()
    category_id = uuid.UUID(category["id"])
    try:
        logs = (
            await admin_client.get(
                "/api/v1/admin/audit",
                params={"action": "CATEGORY_CREATE", "target_id": str(category_id)},
            )
        ).json()
        assert logs["total"] == 1
        row = logs["items"][0]
        assert row["before"] is None
        assert row["after"]["code"] == code
        assert row["after"]["approval_policy"]["steps"][0]["role"] == "DEPT_MANAGER"
        assert row["actor_role"] == "ADMIN"
        assert row["request_id"]

        updated = {
            "steps": [
                {
                    "order": 10,
                    "role": "DEPT_MANAGER",
                    "when": {"gte": ["amount_fen", 0]},
                },
                {
                    "order": 20,
                    "role": "DEPT_HEAD",
                    "when": {"gte": ["amount_fen", 50_000]},
                },
                {
                    "order": 30,
                    "role": "FINANCE",
                    "when": {"gte": ["amount_fen", 500_000]},
                },
            ]
        }
        response = await admin_client.put(
            f"/api/v1/admin/categories/{category_id}/approval-policy",
            json={"approval_policy": updated, "expected_version": 1},
        )
        assert response.status_code == 200, response.text

        logs = (
            await admin_client.get(
                "/api/v1/admin/audit",
                params={
                    "action": "CATEGORY_POLICY_UPDATE",
                    "target_id": str(category_id),
                },
            )
        ).json()
        assert logs["total"] == 1
        row = logs["items"][0]
        assert row["before"]["approval_policy"]["steps"][1]["when"]["gte"][1] == 100_000
        assert row["after"]["approval_policy"]["steps"][1]["when"]["gte"][1] == 50_000
        assert row["after"]["version"] == 2
    finally:
        await _purge(category_id)


async def test_user_create_audit_does_not_store_password(
    admin_client: AsyncClient,
) -> None:
    username = f"t-audit-{uuid.uuid4().hex[:8]}"
    response = await admin_client.post(
        "/api/v1/admin/users",
        json={
            "username": username,
            "password": "Audit-Passw0rd!",
            "full_name": "审计测试账号",
            "roles": ["REQUESTER"],
        },
    )
    assert response.status_code == 201, response.text
    user_id = uuid.UUID(response.json()["id"])
    try:
        logs = (
            await admin_client.get(
                "/api/v1/admin/audit",
                params={"action": "USER_CREATE", "target_id": str(user_id)},
            )
        ).json()
        assert logs["total"] == 1
        after = logs["items"][0]["after"]
        assert after["username"] == username
        assert after["roles"] == ["REQUESTER"]
        serialized = str(after).lower()
        assert "password" not in serialized
        assert "audit-passw0rd" not in serialized
    finally:
        async with SessionFactory() as session:
            await session.execute(
                delete(AuditLogRecord).where(AuditLogRecord.target_id == str(user_id))
            )
            await session.execute(
                delete(UserRoleRecord).where(UserRoleRecord.user_id == user_id)
            )
            await session.execute(delete(UserRecord).where(UserRecord.id == user_id))
            await session.commit()


async def test_audit_requires_admin(client: AsyncClient) -> None:
    response = await client.get("/api/v1/admin/audit")
    assert response.status_code == 401
