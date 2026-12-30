"""M17.3：模型调用的"重试 + 熔断"判据（纯函数，不发网络请求）。

============================ 为什么这件事不能靠"多试几次"解决 ============================
模型接口出错分三类，混在一起重试会让事情更糟：

| 类别 | 例子 | 重试有意义吗 |
| --- | --- | --- |
| 确定性错误 | 400（请求体不合法）、401（密钥错）、模型名不存在 | **没有** —— 重试只是把同一个错误重复 N 次 |
| 瞬时错误 | 429、500/502/503/504、连接超时 | 有 —— 上游抖动/限流，等一下可能就好 |
| **已经往外吐了一半** | 流式响应中途断开 | **没有** —— 用户已经看到一半，重来会出现重复/矛盾的文本 |

最后一行是这个模块存在的核心理由：`stream()` / `stream_turn()` 是**异步生成器**，
第一段文本一旦 `yield` 出去就收不回来了。所以"能不能重试"必须由
**已经发出了多少**共同决定，而不是只看异常类型。

============================ 熔断又是为了什么 ============================
如果上游整个挂了，重试会把它砸得更狠、也会让每个用户都等满超时。
熔断的做法是：连续失败到阈值后**直接快速失败**（`CircuitOpenError`），
过一段时间再放**一个**探针请求过去 —— 探针成功就恢复，失败就继续关着。

这样"上游挂了"这个事实只需要一个人付一次代价，而不是每个请求都付。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

# ------------------------------------------------------------------ 重试判据

#: 值得再试一次的 HTTP 状态码。
#:
#: `429` 与 `5xx` 是"上游说它现在不行"，`408`/`425` 是"这次没赶上的超时"。
#: **刻意不含 400**：请求体不合法时重试 3 次只是把同一个错误写 3 遍日志。
RETRYABLE_STATUS: frozenset[int] = frozenset({408, 425, 429, 500, 502, 503, 504})

#: 值得再试一次的传输层异常类别（按 `type(exc).__name__` 比，避免 domain 依赖 httpx）。
#:
#: 只收"根本没拿到响应"与"连接被掐断"两类；`HTTPStatusError` 不在这里 ——
#: 它的状态码由 `RETRYABLE_STATUS` 判，两层分开才说得清"到底哪个条件放行"。
RETRYABLE_ERROR_KINDS: frozenset[str] = frozenset(
    {
        "ConnectError",
        "ConnectTimeout",
        "ReadTimeout",
        "WriteTimeout",
        "PoolTimeout",
        "ReadError",
        "WriteError",
        "RemoteProtocolError",
        "NetworkError",
    }
)


#: 用户可见的失败话术（2C.5 / #34，2026-12-22）：`failure_reason` 落库、
#: 前端展示都用**固定话术**；异常原文（可能带上游 URL、内部地址）只进日志。
FAILURE_REASON_TIMEOUT = "模型响应超时，请稍后重问"
FAILURE_REASON_UNAVAILABLE = "模型服务暂时不可用，请稍后重试"
FAILURE_REASON_GENERIC = "模型调用失败，请稍后重试"


def model_failure_reason(exc: BaseException) -> str:
    """把模型调用异常归类成**用户可见**的一句话（异常原文不外发）。

    之前三处（流式 / 非流式 / Worker 任务）都把 `{exc}` 原文写进
    `failure_reason` 落库 —— 异常串里可能带着上游 URL、端口、内部地址，
    而这个字段会被前端展示、被证据包导出。分类只看异常的**类**
    （domain 不依赖 HTTP 客户端库，与 `RETRYABLE_ERROR_KINDS` 同一口径）。
    """
    if isinstance(exc, TimeoutError):
        return FAILURE_REASON_TIMEOUT
    if isinstance(exc, CircuitOpenError):
        return "上游模型连续失败，已暂时停止调用（熔断保护中），请稍后再来"
    if type(exc).__name__ in RETRYABLE_ERROR_KINDS or isinstance(exc, ConnectionError):
        return FAILURE_REASON_UNAVAILABLE
    return FAILURE_REASON_GENERIC

#: 判定结果（用字符串而不是 None/True，方便写进日志与测试断言）。
RETRY = "RETRY"
RAISE = "RAISE"


def should_retry(
    *,
    status: int | None,
    error_kind: str,
    yielded_any: bool,
    attempt: int,
    max_attempts: int,
) -> bool:
    """这次失败该不该再试一次。

    参数都是**已经发生的事情的描述**，函数自己不判断当前状态、不发请求：

    - `status`：拿到响应时的状态码；纯传输层失败传 `None`
    - `error_kind`：异常类名（`type(exc).__name__`）
    - `yielded_any`：本次尝试**是否已经往外吐过数据**（吐过就不许重试）
    - `attempt`：这是第几次尝试（从 1 开始）
    - `max_attempts`：总共最多试几次（含第一次）
    """
    if yielded_any:
        # 已经给用户看过一半了：重试会让两段内容叠在一起，比直接报错更糟
        return False
    if attempt >= max_attempts:
        return False
    if status is not None:
        return status in RETRYABLE_STATUS
    return error_kind in RETRYABLE_ERROR_KINDS


def classify(*, status: int | None, error_kind: str, yielded_any: bool, attempt: int, max_attempts: int) -> str:
    """`should_retry` 的字符串形态（日志/事件里用，省得再写一遍三元表达式）。"""
    return (
        RETRY
        if should_retry(
            status=status,
            error_kind=error_kind,
            yielded_any=yielded_any,
            attempt=attempt,
            max_attempts=max_attempts,
        )
        else RAISE
    )


# ------------------------------------------------------------------ 熔断器

STATE_CLOSED = "CLOSED"
STATE_OPEN = "OPEN"
STATE_HALF_OPEN = "HALF_OPEN"


class CircuitOpenError(RuntimeError):
    """熔断打开时的快速失败。

    单独一个异常类型而不是复用 `TimeoutError`：调用方据此能区分
    "上游慢"与"我们主动不发了" —— 前者还要等，后者应当立刻给用户一条明确提示。
    """

    def __init__(self, *, retry_after_seconds: float) -> None:
        self.retry_after_seconds = max(0.0, retry_after_seconds)
        super().__init__(
            f"模型连续失败已熔断，{self.retry_after_seconds:.0f} 秒后再试"
        )


@dataclass
class BreakerConfig:
    """熔断参数。默认值是"能扛住一次上游抖动，又不至于把用户晾太久"。"""

    #: 连续失败几次打开。3 而不是 10：模型调用本身很贵，
    #: 连续 3 次失败基本已经说明上游不是抖动而是坏了。
    failure_threshold: int = 3
    #: 打开后多久放探针过去。30 秒：短到上游恢复后用户不用重开页面，
    #: 长到不会对已经挂掉的服务持续补刀。
    recovery_seconds: float = 30.0

    def __post_init__(self) -> None:
        if self.failure_threshold < 1:
            raise ValueError("failure_threshold 至少为 1")
        if self.recovery_seconds <= 0:
            raise ValueError("recovery_seconds 必须为正")


@dataclass
class CircuitBreaker:
    """三态熔断器（CLOSED / OPEN / HALF_OPEN）。

    时钟是**注入**的（`clock` 默认 `time.monotonic`）：测试里要能"快进 30 秒"
    而不真的睡 30 秒，且 `monotonic` 不受系统时间调整影响 ——
    用 `time.time()` 做窗口，时钟被校准一次就可能让熔断提前或延后打开。
    """

    config: BreakerConfig = field(default_factory=BreakerConfig)
    clock: Callable[[], float] = time.monotonic

    _consecutive_failures: int = field(default=0, init=False)
    _opened_at: float | None = field(default=None, init=False)
    _probing: bool = field(default=False, init=False)

    # ---------------------------------------------------------------- 状态

    @property
    def state(self) -> str:
        """当前状态。OPEN 到了恢复窗口会**自动**变成 HALF_OPEN（不需要外部定时器）。"""
        if self._opened_at is None:
            return STATE_CLOSED
        if self.clock() - self._opened_at >= self.config.recovery_seconds:
            return STATE_HALF_OPEN
        return STATE_OPEN

    @property
    def retry_after_seconds(self) -> float:
        if self._opened_at is None:
            return 0.0
        remaining = self.config.recovery_seconds - (self.clock() - self._opened_at)
        return max(0.0, remaining)

    # ---------------------------------------------------------------- 调用前后

    def before_call(self) -> None:
        """放行或快速失败。HALF_OPEN 时**只放一个**探针 —— 全放会打穿保护。"""
        state = self.state
        if state == STATE_OPEN:
            raise CircuitOpenError(retry_after_seconds=self.retry_after_seconds)
        if state == STATE_HALF_OPEN:
            if self._probing:
                # 探针还没回来：说明上游仍然没响应，别再加人
                raise CircuitOpenError(retry_after_seconds=self.retry_after_seconds)
            self._probing = True

    def record_success(self) -> None:
        self._consecutive_failures = 0
        self._opened_at = None
        self._probing = False

    def record_failure(self) -> None:
        self._probing = False
        self._consecutive_failures += 1
        if self.state == STATE_HALF_OPEN or self._consecutive_failures >= self.config.failure_threshold:
            # HALF_OPEN 里失败 = 探针也失败了，立刻重新关上（不用再等满阈值）
            self._opened_at = self.clock()

    # ---------------------------------------------------------------- 观测

    def snapshot(self) -> dict[str, object]:
        """给日志/自检用的快照。"""
        return {
            "state": self.state,
            "consecutive_failures": self._consecutive_failures,
            "retry_after_seconds": round(self.retry_after_seconds, 3),
        }


# ------------------------------------------------------------------ 共享熔断状态（落库，2026-10-21）
#
# 上面的 `CircuitBreaker` 是**进程内**的：进程一换实例、一重启，计数就归零。
# 单实例开发时看不出问题，多实例/滚动重启时等于没有熔断 ——
# 每个实例都以为自己看到的失败是第一次。
#
# 下面这三个纯函数是"把状态存进数据库"之后的判据：输入是一行状态 + 当前时间，
# 输出是"放行/拒绝（还要等几秒）"或"新的状态"。**它们是纯函数**，
# 所以并发与过期语义可以在毫秒级单测里撞出来，不需要真起两个进程。

#: 放行；剩下的秒数用不到，给 0.0 让调用方不用判 None。
DECISION_ALLOW = "ALLOW"
#: 拒绝（熔断开着，或别人正在探针）。
DECISION_DENY = "DENY"


@dataclass(frozen=True)
class BreakerRow:
    """`circuit_breaker_state` 的一行（时间都是 epoch 秒）。

    `opened_at` 为 None = 从没打开过；`probe_until` 非空 = 有一个探针正在飞。
    """

    failures: int = 0
    opened_at: float | None = None
    probe_until: float | None = None


def cooling_until(row: BreakerRow, *, recovery_seconds: float) -> float | None:
    """熔断窗口结束的时刻；没打开过则 None。"""
    if row.opened_at is None:
        return None
    return row.opened_at + recovery_seconds


def decide_after_claim(
    row: BreakerRow, *, now: float, recovery_seconds: float
) -> tuple[str, float]:
    """拿到（或没拿到）探针位之后，这次调用放不放行。返回 `(决策, 还要等几秒)`。

    ============================ 为什么"要不要放探针"不在这里判 ============================
    "只放一个探针"必须**原子**：两个请求同时读到"窗口过了"，都放行就等于一次放两个。
    所以抢占探针位是数据库里的一条条件更新（`WHERE probe_until IS NULL OR <= now`），
    抢到的那一方把 `probe_until` 写进去，再把**写完之后的那一行**交给这个函数判定。
    """
    window_end = cooling_until(row, recovery_seconds=recovery_seconds)
    if window_end is None:
        return DECISION_ALLOW, 0.0
    if now < window_end:
        return DECISION_DENY, max(0.0, window_end - now)
    if row.probe_until is not None and now < row.probe_until:
        # 窗口已过，但另一个请求正拿着探针：不加人，等它回来
        return DECISION_DENY, max(0.0, row.probe_until - now)
    return DECISION_ALLOW, 0.0


def after_failure(
    row: BreakerRow, *, now: float, failure_threshold: int
) -> BreakerRow:
    """记一次失败之后的新状态。

    ============================ 探针失败为什么要"立刻重开" ============================
    探针放出去说明窗口已经过了。它失败就说明上游还没好 —— 此时若还按
    "再攒满 3 次才打开"处理，剩下的 2 次会给每个用户都按满超时等一遍。
    所以规则是：**已经有 `opened_at`（即刚从半开状态过来）或累计到阈值 → 立刻重新打开**。
    """
    failures = row.failures + 1
    reopened = row.opened_at is not None or failures >= failure_threshold
    return BreakerRow(
        failures=failures,
        opened_at=now if reopened else None,
        # 探针已经结束（失败），把位子让出来，下一轮窗口过后可以再探
        probe_until=None,
    )


def after_success() -> BreakerRow:
    """一次成功之后：计数归零、窗口关闭。"""
    return BreakerRow()
