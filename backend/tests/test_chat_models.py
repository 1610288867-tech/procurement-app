"""OpenAI 兼容工具回合的协议契约。

此前 `stream_turn()` 固定走 Ollama 原生 `/api/chat`；云端 OpenAI 兼容服务
（例如智谱）不提供该路径。这里用本地 HTTP 服务锁定真正的协议行为，
避免只测内部转换函数而漏掉 URL、鉴权、分片聚合和用量上报。
"""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.application.ports import ChatMessage, ToolCall
from app.infrastructure.chat_models import OpenAiCompatibleChat

pytestmark = pytest.mark.unit


class _OpenAiToolHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:  # noqa: N802 - http.server 的约定
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length))
        type(self).requests.append((self.path, dict(self.headers), payload))
        if self.path != "/v1/chat/completions":
            body = b'{"error":"not found"}'
            self.send_response(404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        frames = [
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "search_policy",
                                        "arguments": '{"query":',
                                    },
                                }
                            ]
                        }
                    }
                ]
            },
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "function": {"arguments": '"紧急采购"}'},
                                }
                            ]
                        }
                    }
                ]
            },
            {
                "choices": [],
                "usage": {
                    "prompt_tokens": 23,
                    "completion_tokens": 9,
                    "prompt_tokens_details": {"cached_tokens": 4},
                },
                "model": "glm-5.3-flash",
            },
        ]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for frame in frames:
            chunk = f"data: {json.dumps(frame, ensure_ascii=False)}\n\n".encode()
            self.wfile.write(f"{len(chunk):X}\r\n".encode() + chunk + b"\r\n")
        self.wfile.write(b"0\r\n\r\n")

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


async def test_stream_turn_uses_openai_tool_protocol() -> None:
    handler = _OpenAiToolHandler
    handler.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    tools = [{"type": "function", "function": {"name": "search_policy"}}]
    try:
        model = OpenAiCompatibleChat(
            base_url=f"http://127.0.0.1:{server.server_address[1]}/v1",
            api_key="test-key",
            model="glm-5.3-flash",
        )
        usages = []
        turns = [
            turn
            async for turn in model.stream_turn(
                messages=[
                    ChatMessage(role="user", content="查制度"),
                    ChatMessage(
                        role="tool",
                        content='{"ok":true}',
                        tool_call_id="call_0",
                        tool_name="search_policy",
                    ),
                ],
                tools=tools,
                on_usage=usages.append,
            )
        ]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        await asyncio.sleep(0)

    assert len(turns) == 1
    assert turns[0].text == ""
    assert turns[0].tool_calls == (
        ToolCall(id="call_1", name="search_policy", arguments='{"query":"紧急采购"}'),
    )
    assert usages == [
        type(usages[0])(
            prompt_tokens=23,
            completion_tokens=9,
            cached_input_tokens=4,
            model="glm-5.3-flash",
        )
    ]

    assert len(handler.requests) == 1
    path, headers, payload = handler.requests[0]
    assert path == "/v1/chat/completions"
    assert headers["Authorization"] == "Bearer test-key"
    assert payload["model"] == "glm-5.3-flash"
    assert payload["stream"] is True
    assert payload["tools"] == tools
    tool_message = payload["messages"][1]
    assert tool_message == {
        "role": "tool",
        "content": '{"ok":true}',
        "tool_call_id": "call_0",
    }
