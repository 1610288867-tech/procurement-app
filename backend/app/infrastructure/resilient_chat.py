"""把"重试 + 熔断"包在模型实现外面（M17.3）。

============================ 为什么不改 `chat_models.py` 本身 ============================
`OpenAiCompatibleChat` 是**协议实现**（怎么拼 SSE、怎么解析 NDJSON），
它里面已经有 400 行与协议相关的细节。重试/熔断是**调用策略**，
两者的变更理由完全不同：换供应商要改协议实现，调参要改策略。

所以这里用装饰器式的包装（`ResilientChatModel` 实现同一个 `ChatModelPort`），
`chat_models.py` 一行不改 —— 也就不会有"为了加重试而弄坏解析"这种回归。

============================ 重试的边界在哪里 ============================
`stream()` / `stream_turn()` 都是异步生成器：**第一段数据 `yield` 出去之后就不能重试**。
已经吐了半句再重来，用户会看到两段互相矛盾的文本 —— 比直接报错更糟。
所以判定在 `domain.model_resilience.should_retry`，条件里显式带 `yielded_any`。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from typing import Any

import httpx

from app.application.ports import ChatMessage, ChatModelPort, ModelUsage, TurnResult
from app.domain.grounded_answer import Source
from app.domain.model_resilience import (
    CircuitBreaker,
    CircuitOpenError,
    classify,
    should_retry,
)

logger = logging.getLogger("procurement.model")

#: 默认最多试 3 次（含第一次）。再多次也不会让"密钥错"变对，只会让日志变长。
DEFAULT_MAX_ATTEMPTS = 3

#: 退避基数（秒）：0.2 → 0.4 → 0.8…
#:
#: 不用满指数：模型调用本来就慢（秒级），退避到 5 秒的第三次尝试
#: 用户早就关页面了。0.2/0.4 足够错开一次瞬时抖动。
DEFAULT_BACKOFF_SECONDS = (0.2, 0.4, 0.8)


async def _no_sleep(seconds: float) -> None:  # pragma: no cover - 测试用替身
    _ = seconds


class ResilientChatModel:
    """给任意 `ChatModelPort` 套上重试与熔断，对调用方仍是同一个协议。

    `name` 与 `supports_tools` **原样透传**：上层用它们决定"要不要走 Agent 循环"，
    包装层若把名字改成 "resilient" 之类的，日志里就再也看不出是哪个模型在回答。
    """

    def __init__(
        self,
        inner: ChatModelPort,
        *,
        breaker: CircuitBreaker | None = None,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        backoff_seconds: Sequence[float] = DEFAULT_BACKOFF_SECONDS,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts 至少为 1")
        self._inner = inner
        self._breaker = breaker or CircuitBreaker()
        self._max_attempts = max_attempts
        self._backoff = tuple(backoff_seconds) or (0.0,)
        self._sleep = sleep
        self.name = getattr(inner, "name", "unknown")
        self.supports_tools = bool(getattr(inner, "supports_tools", False))

    # ---------------------------------------------------------------- 公开协议

    async def stream(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        sources: Sequence[Source],
        on_usage: Callable[[ModelUsage], None] | None = None,
    ) -> AsyncIterator[str]:
        async for piece in self._guarded(
            lambda: self._inner.stream(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                sources=sources,
                on_usage=on_usage,
            ),
            operation="stream",
        ):
            yield piece

    async def stream_turn(
        self,
        *,
        messages: Sequence[ChatMessage],
        tools: Sequence[dict[str, Any]],
        on_usage: Callable[[ModelUsage], None] | None = None,
    ) -> AsyncIterator[TurnResult]:
        async for event in self._guarded(
            lambda: self._inner.stream_turn(
                messages=messages, tools=tools, on_usage=on_usage
            ),
            operation="stream_turn",
        ):
            yield event

    # ---------------------------------------------------------------- 观测

    @property
    def breaker_state(self) -> str:
        return self._breaker.state

    def snapshot(self) -> dict[str, object]:
        return {"model": self.name, **self._breaker.snapshot()}

    # ---------------------------------------------------------------- 核心

    async def _guarded(
        self,
        factory: Callable[[], AsyncIterator[Any]],
        *,
        operation: str,
    ) -> AsyncIterator[Any]:
        """跑一次"可能重试"的流式调用。

        注意 `factory` 是**每次尝试重新构造**的：异步生成器是一次性的，
        重试必须重新调 `inner.stream(...)`，不能复用上一次那个已经耗尽的迭代器
        （复用的表现是"第二次立刻 StopAsyncIteration"，看起来像模型返回空字符串）。
        """
        attempt = 0
        while True:
            attempt += 1
            self._breaker.before_call()
            yielded = False
            started = time.perf_counter()
            try:
                async for item in factory():
                    if not yielded:
                        # 拿到第一段数据就算"这次调用活过来了"：后续中途断开
                        # 不该再计一次熔断失败（那属于上游流不稳，不是整个服务挂了）
                        yielded = True
                        self._breaker.record_success()
                    yield item
            except CircuitOpenError:
                raise
            except Exception as exc:  # noqa: BLE001 - 分类后原样抛出
                status = _status_of(exc)
                error_kind = type(exc).__name__
                decision = classify(
                    status=status,
                    error_kind=error_kind,
                    yielded_any=yielded,
                    attempt=attempt,
                    max_attempts=self._max_attempts,
                )
                logger.warning(
                    "model call failed operation=%s model=%s attempt=%d/%d status=%s error=%s yielded=%s decision=%s",
                    operation,
                    self.name,
                    attempt,
                    self._max_attempts,
                    status,
                    error_kind,
                    yielded,
                    decision,
                )
                if not should_retry(
                    status=status,
                    error_kind=error_kind,
                    yielded_any=yielded,
                    attempt=attempt,
                    max_attempts=self._max_attempts,
                ):
                    self._breaker.record_failure()
                    raise
                await self._sleep(self._backoff_for(attempt))
                continue
            else:
                if not yielded:
                    # 一次都没吐数据就正常结束：上游返回了空流。
                    # 这不是失败（不记熔断），但也要留个日志 —— 空回答会被
                    # 上层当成"模型答了空字符串"，而它看起来完全正常。
                    logger.warning(
                        "model returned empty stream operation=%s model=%s attempt=%d duration_ms=%.1f",
                        operation,
                        self.name,
                        attempt,
                        (time.perf_counter() - started) * 1000,
                    )
                    self._breaker.record_success()
                return

    def _backoff_for(self, attempt: int) -> float:
        index = min(attempt - 1, len(self._backoff) - 1)
        return float(self._backoff[index])


def _status_of(exc: BaseException) -> int | None:
    """从异常里取 HTTP 状态码；传输层失败返回 None。"""
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    return int(status) if isinstance(status, int) else None


def wrap_if_remote(model: ChatModelPort) -> ChatModelPort:
    """远端模型才套重试/熔断；本地兜底实现本来就是纯函数，重试没有意义。"""
    if isinstance(model, ResilientChatModel):
        return model
    if _is_local(model):
        return model
    return ResilientChatModel(model)


def _is_local(model: ChatModelPort) -> bool:
    """本地实现判定：按模块名而不是 isinstance —— 避免 infrastructure 反向依赖具体类。"""
    return type(model).__module__.endswith("chat_models") and type(model).__name__ == "LocalExtractiveChat"


def describe(model: ChatModelPort) -> dict[str, object]:
    """自检/日志用的一句话描述。"""
    if isinstance(model, ResilientChatModel):
        return model.snapshot()
    return {"model": getattr(model, "name", "unknown"), "state": "LOCAL"}
