"""真实 llama.cpp chat / embedding 冒烟。

用法：
    .venv/Scripts/python.exe scripts/llamacpp_smoke.py --chat --embedding

脚本复用版本化清单与共享 runtime；权重缺失时先走离线包/下载安装。
输出 JSON 只包含模型内容、tool_calls、usage 和延迟，不写业务数据。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import sys
import time
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        with contextlib.suppress(OSError, ValueError):
            _stream.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, ".")

from app.config import Settings  # noqa: E402
from app.infrastructure.http_client import (  # noqa: E402
    close_shared_http_client,
    shared_http_client,
)
from app.infrastructure.llamacpp_runtime import (  # noqa: E402
    build_llamacpp_chat_spec,
    build_llamacpp_embedding_spec,
    shared_llamacpp_runtime,
    shutdown_llamacpp_runtime,
)


async def _smoke_chat(settings: Settings) -> dict[str, object]:
    runtime = shared_llamacpp_runtime(settings)
    _manifest, spec = await build_llamacpp_chat_spec(settings, runtime)
    client = shared_http_client()
    payload = {
        "model": "qwen2.5-3b-instruct-q4km",
        "stream": False,
        "messages": [
            {"role": "system", "content": "只依据已知信息回答。"},
            {"role": "user", "content": "调用 search_policy 工具查询“公开招标”，不要直接回答。"},
        ],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "search_policy",
                    "parameters": {
                        "type": "object",
                        "properties": {"query": {"type": "string"}},
                        "required": ["query"],
                    },
                },
            }
        ],
    }
    started = time.perf_counter()
    async with runtime.acquire(spec):
        response = await client.post(
            f"http://127.0.0.1:{spec.port}/v1/chat/completions",
            json=payload,
            timeout=120,
        )
        response.raise_for_status()
        body = response.json()
    elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
    choice = body.get("choices", [{}])[0]
    message = choice.get("message", {})
    return {
        "endpoint": "/v1/chat/completions",
        "content": message.get("content"),
        "tool_calls": message.get("tool_calls"),
        "usage": body.get("usage"),
        "wall_ms": elapsed_ms,
    }


async def _smoke_embedding(settings: Settings) -> dict[str, object]:
    runtime = shared_llamacpp_runtime(settings)
    _manifest, spec = await build_llamacpp_embedding_spec(settings, runtime)
    client = shared_http_client()
    payload = {"model": "quentinz/bge-small-zh-v1.5", "input": ["采购审批", "预算预留"]}
    started = time.perf_counter()
    async with runtime.acquire(spec):
        response = await client.post(
            f"http://127.0.0.1:{spec.port}/v1/embeddings",
            json=payload,
            timeout=120,
        )
        response.raise_for_status()
        body = response.json()
    elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
    dimensions = [len(item.get("embedding", [])) for item in body.get("data", [])]
    return {
        "endpoint": "/v1/embeddings",
        "dimensions": dimensions,
        "wall_ms": elapsed_ms,
    }


async def _async_main(args: argparse.Namespace) -> int:
    settings = Settings()
    result: dict[str, object] = {
        "runtime": str(Path(settings.llamacpp_runtime_exe or "backend/.llamacpp/llama-server.exe")),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    try:
        if args.chat:
            result["chat"] = await _smoke_chat(settings)
        if args.embedding:
            result["embedding"] = await _smoke_embedding(settings)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    finally:
        await shutdown_llamacpp_runtime()
        await close_shared_http_client()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--chat", action="store_true")
    parser.add_argument("--embedding", action="store_true")
    args = parser.parse_args()
    if not args.chat and not args.embedding:
        parser.error("至少指定 --chat 或 --embedding")
    return asyncio.run(_async_main(args))


if __name__ == "__main__":
    raise SystemExit(main())
