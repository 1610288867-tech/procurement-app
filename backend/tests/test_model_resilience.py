"""M17.3：重试与熔断的判据（纯函数）+ 一条真连 HTTP 的验证。

============================ 为什么既有单测又有一条集成 ============================
单测能穷举"哪种失败该重试"的**判据**，但它验不了一件事：
**这套判据接上真实的 httpx 错误之后还成立吗** ——
`httpx.HTTPStatusError` 的状态码要从 `.response.status_code` 里取，
而纯函数只收到一个 `status` 参数。取错了，重试就永远不会发生，且不报错。

所以最后一条用例起一个本地小服务：先回两次 503，第三次回一段 SSE，
然后断言"最终拿到了文本，且确实试了 3 次"。
"""

from __future__ import annotations

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.domain.model_resilience import (
    RETRYABLE_STATUS,
    STATE_CLOSED,
    STATE_HALF_OPEN,
    STATE_OPEN,
    BreakerConfig,
    CircuitBreaker,
    CircuitOpenError,
    should_retry,
)
from app.infrastructure.chat_models import OpenAiCompatibleChat
from app.infrastructure.resilient_chat import ResilientChatModel

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------- 判据：该不该重试


def _retry(**overrides: object) -> bool:
    params: dict[str, object] = {
        "status": None,
        "error_kind": "ConnectError",
        "yielded_any": False,
        "attempt": 1,
        "max_attempts": 3,
    }
    params.update(overrides)
    return should_retry(**params)  # type: ignore[arg-type]


def test_transient_status_is_retried() -> None:
    assert _retry(status=429) is True
    assert _retry(status=503) is True
    assert {408, 425, 429, 500, 502, 503, 504} == RETRYABLE_STATUS


def test_deterministic_status_is_not_retried() -> None:
    """400/401/404 重试 3 次只是把同一个错误写 3 遍日志。"""
    for status in (400, 401, 403, 404, 422):
        assert _retry(status=status) is False, status


def test_unknown_exception_is_not_retried() -> None:
    assert _retry(error_kind="ValueError") is False
    assert _retry(error_kind="KeyError") is False


def test_transport_errors_are_retried() -> None:
    for kind in ("ConnectError", "ReadTimeout", "RemoteProtocolError"):
        assert _retry(error_kind=kind) is True, kind


def test_no_retry_after_first_chunk_was_yielded() -> None:
    """已经吐了一半就不许重来：两段文本叠在一起比直接报错更糟。"""
    assert _retry(status=503, yielded_any=True) is False


def test_no_retry_when_attempts_exhausted() -> None:
    assert _retry(attempt=3, max_attempts=3, status=503) is False
    assert _retry(attempt=2, max_attempts=3, status=503) is True


# ---------------------------------------------------------------- 熔断器


def _fixed_clock(start: float = 1000.0):
    """可推进的假时钟（熔断窗口用 `monotonic`，测试不能真睡 30 秒）。"""
    now = {"t": start}

    def clock() -> float:
        return now["t"]

    def advance(seconds: float) -> None:
        now["t"] += seconds

    return clock, advance


def test_breaker_opens_after_threshold_and_fails_fast() -> None:
    clock, _ = _fixed_clock()
    breaker = CircuitBreaker(BreakerConfig(failure_threshold=3, recovery_seconds=30), clock=clock)
    assert breaker.state == STATE_CLOSED

    for _ in range(2):
        breaker.before_call()
        breaker.record_failure()
    assert breaker.state == STATE_CLOSED, "没到阈值不该打开"

    breaker.before_call()
    breaker.record_failure()
    assert breaker.state == STATE_OPEN
    with pytest.raises(CircuitOpenError) as error:
        breaker.before_call()
    assert error.value.retry_after_seconds > 0


def test_breaker_half_open_allows_only_one_probe() -> None:
    clock, advance = _fixed_clock()
    breaker = CircuitBreaker(BreakerConfig(failure_threshold=1, recovery_seconds=30), clock=clock)
    breaker.before_call()
    breaker.record_failure()
    assert breaker.state == STATE_OPEN

    advance(31)
    assert breaker.state == STATE_HALF_OPEN
    breaker.before_call()  # 第一个探针放行
    with pytest.raises(CircuitOpenError):
        breaker.before_call()  # 探针还没回来，不再放第二个


def test_breaker_probe_failure_reopens_immediately() -> None:
    clock, advance = _fixed_clock()
    breaker = CircuitBreaker(BreakerConfig(failure_threshold=1, recovery_seconds=30), clock=clock)
    breaker.before_call()
    breaker.record_failure()

    advance(31)
    breaker.before_call()  # 探针
    breaker.record_failure()
    assert breaker.state == STATE_OPEN, "探针失败要立刻重新关上，而不是再记满阈值"


def test_breaker_probe_success_closes() -> None:
    clock, advance = _fixed_clock()
    breaker = CircuitBreaker(BreakerConfig(failure_threshold=1, recovery_seconds=30), clock=clock)
    breaker.before_call()
    breaker.record_failure()

    advance(31)
    breaker.before_call()
    breaker.record_success()
    assert breaker.state == STATE_CLOSED
    assert breaker.snapshot()["consecutive_failures"] == 0


def test_breaker_config_rejects_nonsense() -> None:
    with pytest.raises(ValueError):
        BreakerConfig(failure_threshold=0)
    with pytest.raises(ValueError):
        BreakerConfig(recovery_seconds=0)


# ---------------------------------------------------------------- 接上真 httpx 的一条验证


class _FlakyModelHandler(BaseHTTPRequestHandler):
    """前 `fail_times` 次回 503，之后回一段 SSE。

    ⚠️ 第三次用 **chunked** 编码而不是 `Content-Length`：这是流式响应的正确写法，
    也让客户端**先看到结束块再看到连接关闭** —— 否则连接被 RST 时 httpx 会把
    "响应读完了"误判成 `ReadError`（本用例曾因此在全量回归里偶发失败）。
    """

    # HTTP/1.1 才允许 chunked；HTTP/1.0 下写 chunk 会被当成正文的一部分。
    protocol_version = "HTTP/1.1"

    fail_times = 2
    attempts = 0

    def do_POST(self) -> None:  # noqa: N802 - http.server 的约定
        type(self).attempts += 1
        if type(self).attempts <= type(self).fail_times:
            self.send_response(503)
            self.send_header("Content-Length", "4")
            self.end_headers()
            self.wfile.write(b"busy")
            self.wfile.flush()
            return
        parts = (
            'data: {"choices":[{"delta":{"content":"好"}}]}\n\n',
            "data: [DONE]\n\n",
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for part in parts:
            chunk = part.encode()
            self.wfile.write(f"{len(chunk):X}\r\n".encode() + chunk + b"\r\n")
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


async def _no_sleep(seconds: float) -> None:
    _ = seconds


@pytest.mark.integration
async def test_wrapper_retries_through_real_http_errors() -> None:
    handler = _FlakyModelHandler
    handler.fail_times = 2
    handler.attempts = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        model = ResilientChatModel(
            OpenAiCompatibleChat(
                base_url=f"http://127.0.0.1:{port}/v1",
                api_key="stub-key",
                model="stub-model",
            ),
            sleep=_no_sleep,
        )
        pieces = [
            piece
            async for piece in model.stream(
                system_prompt="系统提示", user_prompt="用户问题", sources=[]
            )
        ]
    finally:
        server.shutdown()
        server.server_close()
        await asyncio.sleep(0)

    assert "".join(pieces) == "好", "重试之后应当拿到第三那次的内容"
    assert handler.attempts == 3, f"应当重试到第 3 次（实际 {handler.attempts} 次）"
    assert model.breaker_state == STATE_CLOSED, "成功之后熔断要回到关闭"
