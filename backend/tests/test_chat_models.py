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
from typing import Any

import pytest

from app.application.ports import ChatMessage, ToolCall, TurnResult
from app.infrastructure.chat_models import ModelUsage, OpenAiCompatibleChat
from app.infrastructure.http_client import close_shared_http_client, shared_http_client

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


async def test_shared_http_client_has_explicit_application_lifecycle() -> None:
    first = shared_http_client()
    assert shared_http_client() is first

    await close_shared_http_client()
    second = shared_http_client()

    assert second is not first
    assert first.is_closed
    await close_shared_http_client()
    assert second.is_closed


class _OpenAiMultiToolHandler(BaseHTTPRequestHandler):
    """可配置 SSE 帧序列的 OpenAI 兼容工具协议服务。"""

    protocol_version = "HTTP/1.1"
    frames: list[dict[str, object]] = []
    requests: list[tuple[str, dict[str, str], dict[str, Any]]] = []

    def do_POST(self) -> None:  # noqa: N802 - http.server 的约定
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length))
        type(self).requests.append((self.path, dict(self.headers), payload))

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for frame in type(self).frames:
            chunk = f"data: {json.dumps(frame, ensure_ascii=False)}\n\n".encode()
            self.wfile.write(f"{len(chunk):X}\r\n".encode() + chunk + b"\r\n")
        self.wfile.write(b"0\r\n\r\n")

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


def _make_multi_tool_model(server: ThreadingHTTPServer) -> OpenAiCompatibleChat:
    return OpenAiCompatibleChat(
        base_url=f"http://127.0.0.1:{server.server_address[1]}/v1",
        api_key="test-key",
        model="glm-5.3-flash",
    )


async def _collect_stream_turn(
    model: OpenAiCompatibleChat,
    messages: list[ChatMessage],
) -> tuple[list[TurnResult], list[ModelUsage]]:
    tools = [
        {"type": "function", "function": {"name": "search_policy"}},
        {"type": "function", "function": {"name": "list_requests"}},
    ]
    usages: list[ModelUsage] = []
    turns = [
        turn
        async for turn in model.stream_turn(
            messages=messages,
            tools=tools,
            on_usage=usages.append,
        )
    ]
    return turns, usages


async def test_stream_turn_aggregates_interleaved_tool_calls_by_index() -> None:
    handler = _OpenAiMultiToolHandler
    handler.requests = []
    handler.frames = [
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_policy",
                                "type": "function",
                                "function": {
                                    "name": "search_policy",
                                    "arguments": '{"query":"公开',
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
                                "index": 1,
                                "id": "call_request",
                                "type": "function",
                                "function": {
                                    "name": "list_requests",
                                    "arguments": '{"limit":',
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
                                "function": {"arguments": "招标\"}"},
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
                                "index": 1,
                                "function": {"arguments": "20}"},
                            }
                        ]
                    }
                }
            ]
        },
    ]
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        model = _make_multi_tool_model(server)
        turns, _ = await _collect_stream_turn(
            model,
            [ChatMessage(role="user", content="查制度和最近申请")],
        )

        assert turns[0].tool_calls == (
        ToolCall(
            id="call_policy",
            name="search_policy",
            arguments='{"query":"公开招标"}',
        ),
        ToolCall(id="call_request", name="list_requests", arguments='{"limit":20}'),
    )

        assert json.loads(turns[0].tool_calls[0].arguments) == {"query": "公开招标"}
        assert json.loads(turns[0].tool_calls[1].arguments) == {"limit": 20}
        assert getattr(turns[0], "model_tool_call_deltas", ()) == (
            {
                "index": 0,
                "id": "call_policy",
                "type": "function",
                "function": {
                    "name": "search_policy",
                    "arguments": '{"query":"公开',
                },
            },
            {
                "index": 1,
                "id": "call_request",
                "type": "function",
                "function": {
                    "name": "list_requests",
                    "arguments": '{"limit":',
                },
            },
            {"index": 0, "function": {"arguments": "招标\"}"}},
            {"index": 1, "function": {"arguments": "20}"}},
        )

        handler.requests = []
        handler.frames = []
        second_turns, _ = await _collect_stream_turn(
            _make_multi_tool_model(server),
            [
                ChatMessage(role="user", content="查制度和最近申请"),
                ChatMessage(role="assistant", content="", tool_calls=turns[0].tool_calls),
                ChatMessage(
                    role="tool",
                    content='{"ok":true}',
                    tool_call_id="call_policy",
                    tool_name="search_policy",
                ),
                ChatMessage(
                    role="tool",
                    content='{"items":[]}',
                    tool_call_id="call_request",
                    tool_name="list_requests",
                ),
            ],
        )
        assert second_turns[0].tool_calls == ()
        _, _, payload = handler.requests[0]
        assert payload["messages"][2] == {
            "role": "tool",
            "content": '{"ok":true}',
            "tool_call_id": "call_policy",
        }
        assert payload["messages"][3] == {
            "role": "tool",
            "content": '{"items":[]}',
            "tool_call_id": "call_request",
        }
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        await asyncio.sleep(0)


async def test_stream_turn_aggregates_multiple_tool_calls_in_one_frame() -> None:
    handler = _OpenAiMultiToolHandler
    handler.requests = []
    handler.frames = [
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 1,
                                "id": "call_request",
                                "type": "function",
                                "function": {
                                    "name": "list_requests",
                                    "arguments": '{"limit":20}',
                                },
                            },
                            {
                                "index": 0,
                                "id": "call_policy",
                                "type": "function",
                                "function": {
                                    "name": "search_policy",
                                    "arguments": '{"query":"公开招标"}',
                                },
                            },
                        ]
                    }
                }
            ]
        },
    ]
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        model = _make_multi_tool_model(server)
        turns, _ = await _collect_stream_turn(
            model,
            [ChatMessage(role="user", content="查制度和最近申请")],
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        await asyncio.sleep(0)

    assert turns[0].tool_calls == (
        ToolCall(
            id="call_policy",
            name="search_policy",
            arguments='{"query":"公开招标"}',
        ),
        ToolCall(id="call_request", name="list_requests", arguments='{"limit":20}'),
    )
