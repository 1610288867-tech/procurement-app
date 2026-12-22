"""Prometheus 指标 —— 只记"能改变判断"的数。

三条口径（写在这里，是为了以后不随手加）：

1. **路由标签用模板，不用原始路径**。`/api/v1/requests/{request_id}` 而不是
   `/api/v1/requests/8f3c…` —— 否则每个 id 都是一条新的时间序列，
   Prometheus 先被自己的标签撑爆（这条比"少记点数"重要得多）。
2. **慢查询单独记一条计数器，且只记真的慢的**。直方图的 `_count` 已经等于
   查询总数，再记一个"总查询数"是重复；真正要人去查的是**超过阈值的那一小撮**，
   所以它们同时进计数器、进日志（带 request_id，能顺着日志还原现场）。
3. **业务数字不在这里重复记**。提交了多少单、审批了多少单在 `request_events`
   表里（只追加、可回放、带审计）。指标只回答"现在快不快、错不错"，
   不回答"业务做了多少" —— 两边各记一份必然漂移。

指标清单（刻意只有这五个）：

| 指标 | 类型 | 回答什么问题 |
| --- | --- | --- |
| `http_requests_total` | Counter | 哪条路由、什么状态码、多少请求 |
| `http_request_duration_seconds` | Histogram | 延迟分位（P50/P95/P99 由 PromQL 算） |
| `http_inflight_requests` | Gauge | 此刻有多少请求在途（排水/压测时看它） |
| `db_query_duration_seconds` | Histogram | 数据库慢不慢（按语句类型分） |
| `db_slow_queries_total` | Counter | 有多少次查询慢到需要看日志 |

`/metrics` **只在本机/容器网络内暴露**：nginx 只反代 `/api/` 与 `/health/`，
所以浏览器与公网访问不到它（见 `frontend/nginx.conf`）。
"""

from __future__ import annotations

import ctypes
import logging
import os
import time
from collections.abc import Mapping
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine

logger = logging.getLogger("procurement.metrics")

#: 慢查询阈值（秒）。**不做成配置项**：它是"要不要看一眼"的固定口径，
#: 不是部署差异；真要按环境调，改这里一行比多一个开关更可核验。
SLOW_QUERY_SECONDS = 0.5

#: 请求延迟分桶。覆盖"缓存命中几毫秒"到"一次 AI 调用几秒"，
#: 上限 10s 是因为再慢的请求已经在超时/熔断那一层有专门的数了。
_HTTP_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
_DB_BUCKETS = (0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 5.0)

HTTP_REQUESTS = Counter(
    "http_requests_total",
    "HTTP 请求数",
    ["method", "route", "status"],
)
HTTP_DURATION = Histogram(
    "http_request_duration_seconds",
    "HTTP 请求耗时",
    ["method", "route"],
    buckets=_HTTP_BUCKETS,
)
HTTP_INFLIGHT = Gauge(
    "http_inflight_requests",
    "此刻在途的 HTTP 请求数",
)
DB_DURATION = Histogram(
    "db_query_duration_seconds",
    "数据库语句耗时（按语句类型）",
    ["operation"],
    buckets=_DB_BUCKETS,
)
DB_SLOW = Counter(
    "db_slow_queries_total",
    "超过 SLOW_QUERY_SECONDS 的语句数",
    ["operation"],
)
APP_INFO = Gauge(
    "app_info",
    "构建信息（值恒为 1，版本在标签里）",
    ["version"],
)
PROCESS_RESIDENT_MEMORY = Gauge(
    "process_resident_memory_bytes",
    "API 进程当前常驻内存；Windows 用 WorkingSet，Linux/WSL 用 VmRSS",
)
#: 队列可观测（审查添加项 6 / RISKS #41，2026-12-22）：抓取时实时查库，
#: 不靠 Worker 上报 —— Worker 不导出 /metrics，跨进程的 Gauge 只有这一条路。
AGENT_TASK_QUEUE = Gauge(
    "agent_task_queue",
    "Agent 任务队列深度（按状态）",
    ["status"],
)
OUTBOX_PENDING = Gauge(
    "outbox_pending_total",
    "Outbox 里尚无任何投递记录的事件数（通知积压）",
)

#: 当前请求的 request_id。中间件写、数据库钩子读 —— 这样"慢查询"日志能和
#: 访问日志对上，不用在 SQL 里塞 trace id。
_request_id: ContextVar[str] = ContextVar("request_id", default="-")


def set_request_id(request_id: str) -> None:
    _request_id.set(request_id)


def current_request_id() -> str:
    return _request_id.get()


def resident_memory_bytes() -> int:
    """读取当前 API 进程常驻内存；读不到时抛错，不用 0 冒充未知。"""

    if os.name == "nt":
        # wintypes 只能在 Windows 上导入（CPython 在非 Windows 上对
        # `VARIANT_BOOL(_type_="v")` 直接抛 ValueError），本模块又被
        # main.py / database.py 无条件导入 —— 顶层 import 会让 Linux
        # 容器在导入阶段就起不来，所以延迟到真正读内存的分支里。
        from ctypes import wintypes

        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = (
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
                # Windows 会按 PROCESS_MEMORY_COUNTERS_EX 形状写满 72 字节；
                # 没有这个保留字段时，外层多给的 cb 会造成越界写入。
                ("ReservedExtra", ctypes.c_size_t),
            )

        kernel32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = (
            wintypes.HANDLE,
            ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
            wintypes.DWORD,
        )
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        counters = PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
        handle = kernel32.GetCurrentProcess()
        ok = psapi.GetProcessMemoryInfo(
            handle,
            ctypes.byref(counters),
            counters.cb,
        )
        if not ok:
            raise OSError("GetProcessMemoryInfo failed")
        return int(counters.WorkingSetSize)

    for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
        if line.startswith("VmRSS:"):
            value_part, unit = line.split(":", 1)[1].strip().split()
            if unit != "kB":
                raise ValueError(f"未知的 /proc/self/status 内存单位：{unit}")
            return int(value_part) * 1024
    raise OSError("无法从 /proc/self/status 读取 VmRSS")


def render() -> bytes:
    """给 `/metrics` 用：Prometheus 文本格式。"""
    PROCESS_RESIDENT_MEMORY.set(resident_memory_bytes())
    return generate_latest()


def content_type() -> str:
    return CONTENT_TYPE_LATEST


def observe_http(*, method: str, route: str, status: int, seconds: float) -> None:
    HTTP_REQUESTS.labels(method=method, route=route, status=str(status)).inc()
    HTTP_DURATION.labels(method=method, route=route).observe(seconds)


def observe_db(*, operation: str, seconds: float) -> None:
    DB_DURATION.labels(operation=operation).observe(seconds)
    if seconds >= SLOW_QUERY_SECONDS:
        DB_SLOW.labels(operation=operation).inc()
        # 只记语句类型 + 耗时 + request_id，**不记 SQL 原文**：
        # 原文里可能有金额、手机号、密码哈希。要还原现场，按 request_id 搜访问日志。
        logger.warning(
            "db slow query operation=%s duration_ms=%.1f request_id=%s",
            operation,
            seconds * 1000,
            current_request_id(),
        )


def route_template(scope: Mapping[str, Any], raw_path: str) -> str:
    """把 `/requests/8f3c…` 归并成 `/requests/{request_id}`。

    没有匹配到路由（404、静态文件、爬虫乱打）的统一记 `<unmatched>`：
    它们不该各自成为一条时间序列，但"404 有多少"仍然是有用的数。
    """
    route = scope.get("route")
    template = getattr(route, "path", None)
    if isinstance(template, str) and template:
        return template
    return "<unmatched>"


def install_db_metrics(engine: AsyncEngine) -> None:
    """把 SQL 计时挂到引擎上（SQLAlchemy 同步事件层，异步引擎同样触发）。

    为什么挂在引擎而不是每个仓库：仓库有十几个，漏一个就少一条数据；
    引擎只有一个，挂一次就够。代价是**所有**语句都计一遍，这正是我们要的。
    """
    sync_engine = engine.sync_engine

    @event.listens_for(sync_engine, "before_cursor_execute")
    def _before(
        conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, executemany: bool
    ) -> None:
        context._metrics_started_at = time.perf_counter()

    @event.listens_for(sync_engine, "after_cursor_execute")
    def _after(
        conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, executemany: bool
    ) -> None:
        started = getattr(context, "_metrics_started_at", None)
        if started is None:
            return
        context._metrics_started_at = None
        observe_db(operation=statement_kind(statement), seconds=time.perf_counter() - started)


def statement_kind(statement: str) -> str:
    """语句类型只取首词：`select` / `insert` / `update` / `delete` / 其它。

    `WITH … SELECT` 记成 `with` 而不是 `select` —— 按首词归类是**可解释**的，
    比"猜它底层是不是 select"更不容易错，也不影响看延迟。
    """
    head = statement.lstrip().split(None, 1)[0].lower() if statement.strip() else "other"
    return head if head in {"select", "insert", "update", "delete", "with"} else "other"
