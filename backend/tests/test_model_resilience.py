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
from collections.abc import AsyncIterator, Callable, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest

from app.application.ports import ModelUsage, TurnResult
from app.domain.model_resilience import (
    DECISION_ALLOW,
    DECISION_DENY,
    FAILURE_REASON_GENERIC,
    FAILURE_REASON_TIMEOUT,
    FAILURE_REASON_UNAVAILABLE,
    RETRYABLE_STATUS,
    STATE_CLOSED,
    STATE_HALF_OPEN,
    STATE_OPEN,
    BreakerConfig,
    BreakerRow,
    CircuitBreaker,
    CircuitOpenError,
    after_failure,
    after_success,
    decide_after_claim,
    model_failure_reason,
    should_retry,
)
from app.infrastructure.chat_models import LocalExtractiveChat, OpenAiCompatibleChat
from app.infrastructure.resilient_chat import ResilientChatModel, wrap_if_remote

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


async def test_concurrent_stream_attempts_keep_retry_ledger_isolated() -> None:
    """并发请求不能共享包装器里的“当前第几次尝试”状态。"""

    class InterleavedModel:
        name = "interleaved"
        supports_tools = False
        attempts = 0

        async def stream(
            self,
            *,
            system_prompt: str,
            user_prompt: str,
            sources: Sequence[Any],
            on_usage: Callable[[Any], None] | None = None,
        ) -> AsyncIterator[str]:
            _ = system_prompt, sources
            if user_prompt == "first":
                self.attempts += 1
                if on_usage is not None:
                    on_usage(ModelUsage(prompt_tokens=1))
                if self.attempts < 2:
                    raise httpx.ConnectError("first failed")
                yield "first"
                return
            if on_usage is not None:
                on_usage(ModelUsage(prompt_tokens=2))
            yield "second"

    model = ResilientChatModel(InterleavedModel(), sleep=_no_sleep)
    first_usage: list[Any] = []
    second_usage: list[Any] = []

    async def collect(user_prompt: str, usage: list[Any]) -> str:
        return "".join(
            [
                piece
                async for piece in model.stream(
                    system_prompt="s",
                    user_prompt=user_prompt,
                    sources=[],
                    on_usage=usage.append,
                )
            ]
        )

    await asyncio.gather(
        collect("first", first_usage),
        collect("second", second_usage),
    )

    assert [item.retry_count for item in first_usage] == [0, 1]
    assert [item.retry_count for item in second_usage] == [0]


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
    assert await model.state() == STATE_CLOSED, "成功之后熔断要回到关闭"


def test_local_execution_capability_is_declared_not_inferred_by_name() -> None:
    class NewLocalChat:
        name = "embedded-local"
        supports_tools = True
        execution_location = "local"

        async def stream(self, **_: Any) -> AsyncIterator[str]:
            yield ""

        async def stream_turn(self, **_: Any) -> AsyncIterator[Any]:
            yield TurnResult()

    assert isinstance(wrap_if_remote(NewLocalChat()), NewLocalChat)
    assert LocalExtractiveChat().execution_location == "local"
    assert OpenAiCompatibleChat(
        base_url="http://127.0.0.1:1/v1",
        api_key="unused",
        model="remote",
    ).execution_location == "remote"


# ---------------------------------------------------------------- P0：共享状态判据
#
# 这一组是纯函数，覆盖"从共享表里读出来的那一行"该怎么判。
# 真正把行锁在数据库里的是 store 的集成测试（`test_circuit_breaker_store.py`），
# 这里只保证判据本身对：窗口未过 → 拒；探针在飞 → 只等不加入；窗口过了 → 放一个。


def test_closed_row_allows_every_call() -> None:
    assert decide_after_claim(BreakerRow(), now=1000.0, recovery_seconds=30.0) == (
        DECISION_ALLOW,
        0.0,
    )


def test_open_window_denies_and_reports_remaining_seconds() -> None:
    row = BreakerRow(failures=3, opened_at=1000.0)
    decision, wait = decide_after_claim(row, now=1010.0, recovery_seconds=30.0)
    assert decision == DECISION_DENY
    assert wait == pytest.approx(20.0)


def test_probe_in_flight_is_not_joined() -> None:
    """窗口已过、但别人正拿着探针：**不加人**，只告诉它还要等多久。

    这一条是"只放一个探针"的一半 —— 另一半在 store 的条件更新里（原子抢占）。
    """
    row = BreakerRow(failures=3, opened_at=1000.0, probe_until=1040.0)
    decision, wait = decide_after_claim(row, now=1031.0, recovery_seconds=30.0)
    assert decision == DECISION_DENY
    assert wait == pytest.approx(9.0)


def test_window_passed_after_probe_expiry_allows_probe() -> None:
    row = BreakerRow(failures=3, opened_at=1000.0, probe_until=1035.0)
    assert decide_after_claim(row, now=1040.0, recovery_seconds=30.0) == (
        DECISION_ALLOW,
        0.0,
    )


def test_failures_below_threshold_do_not_open() -> None:
    row = after_failure(BreakerRow(failures=1), now=1000.0, failure_threshold=3)
    assert row.failures == 2
    assert row.opened_at is None


def test_reaching_threshold_opens_at_that_moment() -> None:
    row = after_failure(BreakerRow(failures=2), now=1000.0, failure_threshold=3)
    assert row.failures == 3
    assert row.opened_at == 1000.0


def test_probe_failure_reopens_immediately_without_reaccumulating() -> None:
    """探针失败 → 立刻重开，**不从 0 再攒 3 次**（否则每个用户都要再等满一轮）。"""
    row = after_failure(
        BreakerRow(failures=3, opened_at=900.0, probe_until=930.0),
        now=1000.0,
        failure_threshold=3,
    )
    assert row.opened_at == 1000.0
    assert row.probe_until is None


def test_success_clears_everything() -> None:
    assert after_success() == BreakerRow()


# ---------------------------------------------------------------- P0：结构化 CIRCUIT_OPEN
#
# 为什么这两条要紧：熔断打开时如果只回一个"503 + 一句话"，前端会重试、模型会换措辞再问，
# 熔断期间流量反而更高（AWS 那篇断路器实践的原话）。所以响应里必须机器可读地说
# "别重试"和"等几秒"。这里直接调处理器与流式错误构造函数，不依赖真模型。


class _FakeRequest:
    """只带 `state.request_id` 与 `url.path` 的最小替身（处理器只用到这两个）。"""

    def __init__(self, request_id: str = "req-1", path: str = "/api/v1/chat") -> None:
        self.state = type("State", (), {"request_id": request_id})()
        self.url = type("Url", (), {"path": path})()


async def test_circuit_open_handler_is_structured_and_says_do_not_retry() -> None:
    import json

    from app.main import circuit_open_handler

    response = await circuit_open_handler(
        _FakeRequest(), CircuitOpenError(retry_after_seconds=12.34)
    )
    assert response.status_code == 503
    error = json.loads(response.body)["error"]
    assert error["code"] == "CIRCUIT_OPEN"
    assert error["retryable"] is False
    assert error["retry_after_seconds"] == 12.3
    assert error["request_id"] == "req-1"
    assert "不要" in error["hint"], "提示必须明确劝阻重试，否则调用方还会再试"


def test_stream_error_event_uses_the_same_vocabulary() -> None:
    from app.application.coordinators.knowledge import model_error_event

    circuit = model_error_event(CircuitOpenError(retry_after_seconds=5.0))
    assert circuit["code"] == "CIRCUIT_OPEN"
    assert circuit["retryable"] is False
    assert circuit["retry_after_seconds"] == 5.0

    transient = model_error_event(RuntimeError("连接被重置"))
    assert transient["code"] == "MODEL_CALL_FAILED"
    assert transient["retryable"] is True


def test_model_failure_reason_classifies_without_raw_text() -> None:
    """失败原因只给**固定话术**，异常原文不外发（2C.5 / #34，2026-12-22）。

    `failure_reason` 会落库并进前端展示 —— 之前三处都写 `{exc}` 原文，
    异常串可能带上游 URL / 内部地址。分类只看异常的类，
    与 `RETRYABLE_ERROR_KINDS` 同一口径。
    """
    assert model_failure_reason(TimeoutError()) == FAILURE_REASON_TIMEOUT
    circuit = CircuitOpenError(retry_after_seconds=12.0)
    assert "熔断" in model_failure_reason(circuit)
    # domain 不 import httpx，传输层按类名比 —— 测试里造一个同名类
    connect_error = type("ConnectError", (Exception,), {})("http://10.0.0.1:8080")
    assert model_failure_reason(connect_error) == FAILURE_REASON_UNAVAILABLE
    assert model_failure_reason(RuntimeError("内部地址 x")) == FAILURE_REASON_GENERIC
    # 任何分类都不包含异常原文
    for exc in (
        TimeoutError("http://10.0.0.1"),
        RuntimeError("postgres://app:secret@db/procurement"),
    ):
        assert "10.0.0.1" not in model_failure_reason(exc)
        assert "postgres://" not in model_failure_reason(exc)
