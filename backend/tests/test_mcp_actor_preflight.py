"""MCP server 启动预检（B 组⑤）的三条拒绝路径。

`_load_actor` 在**每次启动**时载入 `MCP_ACTOR_USERNAME` 指定的身份：
配置缺失、账号不存在、账号已停用都必须直接失败 —— 静默兜底（尤其默认
admin）等于"配置漏了还以最大可见范围跑只读工具"。此前三条路径都没有用例。
"""

from __future__ import annotations

import pytest
from sqlalchemy import update

from app.database import SessionFactory
from app.infrastructure.records.auth import UserRecord
from app.mcp_server import ACTOR_ENV, _load_actor

pytestmark = pytest.mark.integration


async def test_missing_env_refuses_to_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ACTOR_ENV, raising=False)
    async with SessionFactory() as session:
        with pytest.raises(RuntimeError, match="MCP_ACTOR_USERNAME"):
            await _load_actor(session)


async def test_unknown_user_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ACTOR_ENV, "no-such-mcp-actor")
    async with SessionFactory() as session:
        with pytest.raises(RuntimeError, match="不存在"):
            await _load_actor(session)


async def test_disabled_user_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, user_factory
) -> None:
    account = await user_factory(roles=["REQUESTER"])
    async with SessionFactory() as session:
        await session.execute(
            update(UserRecord).where(UserRecord.id == account.id).values(active=False)
        )
        await session.commit()

    monkeypatch.setenv(ACTOR_ENV, account.username)
    async with SessionFactory() as session:
        with pytest.raises(RuntimeError, match="停用"):
            await _load_actor(session)
