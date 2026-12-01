"""MCP 只读工具服务（阶段 4.5）。

============================ 它是什么 ============================
一个 **stdio 的 MCP server**，把系统里已有的只读工具（`application/tools.py`）
原样暴露给外部 MCP 客户端（Claude Desktop、IDE 插件、自写的脚本）。

    python -m app.mcp_server        # 由客户端拉起，不需要自己起端口

============================ 三条刻意保持的约束 ============================
1. **只读**：`tool_specs()` 里 `mutating=True` 的（`create_purchase_draft`）不暴露。
   写操作必须走"模型提议 → 人确认 → 用令牌执行"那两段式，而 MCP 客户端
   没有那个确认界面 —— 暴露它等于给模型一条绕过人工确认的捷径。
2. **身份不来自客户端参数**：本次以哪个用户身份查数据，由启动前设的环境变量
   `MCP_ACTOR_USERNAME` 决定（默认 `admin`）。工具参数里**没有**任何身份字段，
   与 HTTP 侧同一个约定（见 `application/tools.py` 的四道关口）。
3. **权限与审计走同一套**：这里不另写查询，直接调 `run_tool()` → 采购/审批用例层，
   于是"能看什么"的判定与接口完全一致（`resolve_request_scope` 只有一处）。

============================ 为什么不在这里装额外日志 ============================
stdio 传输把 **stdout 当协议通道**，任何 `print()` 都会污染 JSON-RPC 流。
所以本模块只往 **stderr** 写日志（`logging` 默认的 StreamHandler 就是 stderr）。
业务日志仍由用例层正常写（Pino/structlog 那一套），不受影响。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from typing import Any

from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from app.application.coordinators.auth import Principal
from app.application.tools import ToolOutcome, run_tool, tool_specs
from app.boundaries.http.approvals import approval_coordinator
from app.boundaries.http.knowledge import knowledge_coordinator
from app.boundaries.http.requests import purchase_coordinator
from app.database import SessionFactory
from app.infrastructure.repositories.user_repo import UserRepository

logger = logging.getLogger("procurement.mcp")

#: 以谁的身份查数据。**必须在启动前设好**，因为它决定可见范围。
ACTOR_ENV = "MCP_ACTOR_USERNAME"
DEFAULT_ACTOR = "admin"

#: 不暴露给 MCP 客户端的工具（写操作，需要人工确认那一步）。
EXCLUDED_TOOLS = frozenset(
    {
        "create_purchase_draft",
        "list_purchase_categories",
        "preview_purchase_submission",
    }
)


def _exposed_specs() -> list[Any]:
    """MCP 暴露的工具清单：`tool_specs(include_policy=True)` 减去写工具。

    `include_policy=True` 让外部客户端也能查制度原文 —— 这是本系统最有价值的
    只读能力，且它同样走"同一套检索口径"（`KnowledgeCoordinator.policy_tool`）。
    """
    return [spec for spec in tool_specs(include_policy=True) if spec.name not in EXCLUDED_TOOLS]


async def _load_actor(session: Any) -> Principal:
    """按 `MCP_ACTOR_USERNAME` 载入调用者身份；找不到就**直接失败**。

    为什么不给一个"匿名"兜底：只读工具照样会返回业务数据，匿名等于放开可见范围。
    启动配置错了就应当起不来，而不是安静地以某个默认身份跑。
    """
    username = (os.environ.get(ACTOR_ENV) or DEFAULT_ACTOR).strip().lower()
    users = UserRepository(session)
    record = await users.find_by_username(username)
    if record is None:
        raise RuntimeError(
            f"{ACTOR_ENV}={username!r} 对应的账号不存在（MCP server 不会以匿名身份运行）"
        )
    roles = tuple(await users.roles_of(record.id))
    return Principal(
        id=record.id,
        username=record.username,
        full_name=record.full_name,
        department_id=record.department_id,
        roles=roles,
    )


async def _call(name: str, arguments: dict[str, Any] | None) -> ToolOutcome:
    """一次工具调用：一个会话、一个身份、走 `run_tool` 的四道关口。"""
    specs = _exposed_specs()
    async with SessionFactory() as session:
        actor = await _load_actor(session)
        knowledge = knowledge_coordinator(session)
        return await run_tool(
            name=name,
            arguments=arguments or {},
            specs=specs,
            actor=actor,
            purchase=purchase_coordinator(session),
            approval=approval_coordinator(session),
            # 只有查制度那个工具需要检索器；其余工具传 None（与 Agent 侧一致）
            search_policy=knowledge.policy_tool() if name == "search_policy" else None,
        )


def build_server() -> Server:
    """构造 MCP server（不启动）。**单独抽出来是为了让探针能直接测。**"""
    server: Server = Server("procurement-app")

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        return [
            types.Tool(
                name=spec.name,
                description=spec.description,
                inputSchema=spec.schema,
            )
            for spec in _exposed_specs()
        ]

    @server.call_tool()
    async def call_tool(name: str, arguments: dict[str, Any] | None) -> list[types.ContentBlock]:
        outcome = await _call(name, arguments)
        # 工具的 payload 本来就是"给模型看的 JSON"；原样透传，不在这里改形状。
        text = json.dumps(outcome.payload, ensure_ascii=False, indent=2)
        logger.info(
            "mcp tool call name=%s ok=%s summary=%s", name, outcome.ok, outcome.summary
        )
        return [types.TextContent(type="text", text=text)]

    return server


async def main() -> None:
    logging.basicConfig(
        level=os.environ.get("MCP_LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        # 显式 stderr：stdio 传输里 stdout 是协议通道
        stream=sys.stderr,
    )
    server = build_server()
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
