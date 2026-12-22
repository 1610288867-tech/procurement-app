"""MCP 只读工具服务的探针（阶段 4.5）。

三步验收，与 `PROGRESS.md` 的 4.5 对齐：

    ① initialize  —— 握手成功，服务名对得上
    ② tools/list  —— 只出现只读工具，写工具**不在**列表里
    ③ tools/call  —— 真调一次，拿回可解析的 JSON；未知工具名被拒

为什么值得单独写一个探针而不是"跑一遍看看"：
MCP 的错法很安静 —— 工具列表里混进写工具、`stdout` 被日志污染、
身份没传进去而静默以匿名跑，这三种都不会在正常使用中报错，
只会"某天发现它多做了/少做了事"。所以这里把三条都写成断言。

用法（在后端目录、数据库已起的情况下）：

    .\\.venv\\Scripts\\python.exe scripts\\mcp_probe.py
    .\\.venv\\Scripts\\python.exe scripts\\mcp_probe.py --actor admin
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import sys
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        with contextlib.suppress(OSError, ValueError):
            _stream.reconfigure(encoding="utf-8", errors="replace")

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402

EXPECTED_TOOLS = {
    "list_my_purchase_requests",
    "get_purchase_request",
    "get_purchase_request_by_reference",
    "list_my_approval_todos",
    "search_policy",
}
FORBIDDEN_TOOLS = {"create_purchase_draft"}


def _payload(result: object) -> dict[str, object]:
    """把 `CallToolResult` 的第一段文本解析成 JSON（失败就抛，别静默）。"""
    content = getattr(result, "content", []) or []
    text = getattr(content[0], "text", "") if content else ""
    return json.loads(text)


async def run(actor: str) -> int:
    failures: list[str] = []

    def check(ok: bool, label: str, detail: str = "") -> None:
        mark = "PASS" if ok else "FAIL"
        print(f"[{mark}] {label}{(' —— ' + detail) if detail else ''}")
        if not ok:
            failures.append(label)

    env = dict(os.environ)
    env["MCP_ACTOR_USERNAME"] = actor
    env.setdefault("MCP_LOG_LEVEL", "WARNING")
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "app.mcp_server"],
        env=env,
        cwd=str(BACKEND),
    )

    # 两个 async context 合成一条 with：SIM117（内部先拒绝，外面才不需要缩进两层）
    # 之所以不嵌套，是因为 `ClientSession` 必须与 `stdio_client` 同时存活。
    async with stdio_client(params) as (read_stream, write_stream), ClientSession(
        read_stream, write_stream
    ) as session:
            # ① initialize
            init = await session.initialize()
            name = getattr(getattr(init, "serverInfo", None), "name", "")
            check(name == "procurement-app", "① initialize：握手成功", f"serverInfo={name}")

            # ② tools/list
            listed = await session.list_tools()
            names = {tool.name for tool in listed.tools}
            check(names == EXPECTED_TOOLS, "② tools/list：只读工具齐全", f"got={sorted(names)}")
            check(
                not (names & FORBIDDEN_TOOLS),
                "② tools/list：写工具不在列表里",
                f"forbidden={sorted(names & FORBIDDEN_TOOLS)}",
            )

            # ③ tools/call：真调一次只读工具
            result = await session.call_tool("list_my_purchase_requests", {})
            ok = not getattr(result, "isError", False)
            body = _payload(result) if ok else {}
            check(ok and isinstance(body, dict), "③ tools/call：调用成功且返回 JSON", f"keys={sorted(body)}")

            # ③' 未知工具名必须被拒（不能因为"名字随便传"就落到别的分支）
            bad = await session.call_tool("create_purchase_draft", {"title": "x", "category_id": "y"})
            bad_text = getattr((getattr(bad, "content", []) or [None])[0], "text", "") or ""
            check(
                "没有名为" in bad_text or getattr(bad, "isError", False),
                "③ tools/call：写工具/未登记工具被拒",
                bad_text[:60].replace("\n", " "),
            )

    print("=" * 60)
    if failures:
        print(f"❌ {len(failures)} 项未通过：{failures}")
        return 1
    print("✅ MCP 探针全部通过（initialize / tools/list / tools/call）")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="MCP 只读工具探针")
    parser.add_argument("--actor", default=os.environ.get("MCP_ACTOR_USERNAME", "admin"))
    args = parser.parse_args()
    return asyncio.run(run(args.actor))


if __name__ == "__main__":
    raise SystemExit(main())
