"""FastAPI 应用入口。

M0 阶段这里只有健康检查；M1 起开始挂业务路由。

三个健康检查端点，用途不同：

| 端点 | 作用 | 依赖数据库？ |
| --- | --- | --- |
| `/health/live` | 进程活着（总是 200） | 否 |
| `/health/ready` | 依赖就绪（数据库能连） | 是 |
| `/health/db` | 打印数据库版本，排查用 | 是 |
| `/health/ai` | AI 依赖（模型配置 / 可达 / 模型是否安装），**不调用推理** | 否 |

统一错误体与 request_id 也在这里定死（见 errors.py 的说明）。
"""

from __future__ import annotations

import logging
import math
import socket
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.boundaries.http import (
    admin,
    agent_runs,
    agent_tasks,
    ai_metrics,
    approvals,
    attachments,
    audit,
    auth,
    catalog,
    control,
    event_notifications,
    fulfillment,
    knowledge,
    policy,
    settlement,
    sourcing,
)
from app.boundaries.http import requests as requests_api
from app.boundaries.http import tracking as tracking_api
from app.config import get_settings
from app.database import SessionFactory, engine
from app.domain.model_resilience import CircuitOpenError
from app.errors import BusinessError
from app.infrastructure.ai_readiness import AiReadinessProbe
from app.infrastructure.audit_sink import record_denied_attempt
from app.infrastructure.http_client import close_shared_http_client
from app.infrastructure.lifecycle import drain
from app.infrastructure.llamacpp_runtime import shutdown_llamacpp_runtime
from app.infrastructure.metrics import (
    APP_INFO,
    HTTP_INFLIGHT,
    observe_http,
    route_template,
    set_request_id,
)
from app.infrastructure.metrics import (
    content_type as metrics_content_type,
)
from app.infrastructure.metrics import (
    render as render_metrics,
)
from app.infrastructure.rate_limit_sweeper import RateLimitSweeper

settings = get_settings()

logging.basicConfig(
    level=settings.log_level,
    format="%(asctime)s level=%(levelname)s logger=%(name)s %(message)s",
)
logger = logging.getLogger("procurement")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """启动清理任务；**收尾按顺序排水**（M17.1）。

    顺序是"停止接新 → 等在途 → 停清理任务 → 释放连接池"，理由与代价写在
    `infrastructure/lifecycle.py` 的模块说明里。这里只负责把它执行出来，
    并把三个数写进日志 —— 停机是否干净，事后只能靠这行日志判断。

    ⚠️ 清理任务必须在 `engine.dispose()` **之前**停：它是唯一一个
    "没事也会用连接"的后台任务，停晚了会拿着已关闭的池去扫表。
    """
    sweeper = RateLimitSweeper()
    await sweeper.start()
    try:
        yield
    finally:
        started = time.perf_counter()
        inflight_at_drain = drain.begin_drain()
        drained, remaining = await drain.wait_drained()
        await sweeper.stop()
        await shutdown_llamacpp_runtime()
        await close_shared_http_client()
        await engine.dispose()
        logger.info(
            "shutdown drain inflight_at_drain=%d drained=%s remaining=%d wait_ms=%.1f",
            inflight_at_drain,
            drained,
            remaining,
            (time.perf_counter() - started) * 1000,
        )


app = FastAPI(
    title="企业采购审批系统",
    description="个人学习项目：动态多级审批 / 预算并发预留 / 三单匹配",
    version="0.1.0",
    lifespan=lifespan,
)

# 版本作为标签打进去：以后看板能区分"部署前/部署后"，
# 不靠人工记"这段数是什么时候的"。
APP_INFO.labels(version=app.version).set(1)


def _sanitize_request_id(raw: str | None) -> str | None:
    """清洗客户端带来的 X-Request-Id：截到 64 字符、去掉控制字符。

    这个值会进**响应头、访问日志、错误体、审计与拒绝留痕** ——
    不清洗的话，超长值会让 `String(64)` 的留痕插入失败被吞（越权试探不留痕），
    换行/控制字符则是日志与响应头的注入面。服务端自生成的那份（uuid4 片段）天然干净。
    """
    if not raw:
        return None
    cleaned = "".join(char for char in raw if char.isprintable() and not char.isspace())
    return cleaned[:64] or None


@app.middleware("http")
async def observability_middleware(request: Request, call_next):
    """给每个请求打上 request_id，记一条访问日志，并记两笔指标。

    request_id 同时进响应头、错误体和 `ContextVar`：出错时你在日志里搜这 12 个
    字符就能还原整条请求链路；慢查询那行日志也带同一个 id，所以"接口慢"
    和"哪条 SQL 慢"能对上（M18 之后的阶段 2）。

    指标记在 `finally` 里：**抛异常的请求也必须进计数**。否则错误率会被
    "没人记账的那部分"系统性低估 —— 那正是最该被看见的部分。
    """
    request_id = _sanitize_request_id(request.headers.get("X-Request-Id")) or uuid.uuid4().hex[:12]
    request.state.request_id = request_id
    set_request_id(request_id)

    started = time.perf_counter()
    HTTP_INFLIGHT.inc()
    status_code = 500  # 抛异常时按 500 记：没走到赋值就说明没拿到响应
    try:
        # 排水开始后**不再让新请求进事务**（M17.1）。返回 503 而不是直接断连接：
        # 客户端能看到"服务正在关"这种可重试的明确原因，而不是一个空的连接错误。
        if drain.draining:
            response = JSONResponse(
                status_code=503,
                content={
                    "error": {
                        "code": "SERVER_DRAINING",
                        "message": "服务正在优雅停机，请稍后重试",
                        "request_id": request_id,
                    }
                },
                headers={"X-Request-Id": request_id},
            )
        else:
            async with drain.track():
                response = await call_next(request)

        status_code = response.status_code
        response.headers["X-Request-Id"] = request_id
        return response
    finally:
        elapsed = time.perf_counter() - started
        HTTP_INFLIGHT.dec()
        observe_http(
            method=request.method,
            route=route_template(request.scope, request.url.path),
            status=status_code,
            seconds=elapsed,
        )
        logger.info(
            "request method=%s path=%s status=%s request_id=%s duration_ms=%.1f",
            request.method,
            request.url.path,
            status_code,
            request_id,
            elapsed * 1000,
        )


@app.exception_handler(BusinessError)
async def business_error_handler(request: Request, exc: BusinessError) -> JSONResponse:
    """业务错误 → 统一错误体。

    **403 额外留痕**（M14）：越权/越级/无权被拒时必须留下"谁、什么时候、
    想动什么"。以前这类事件只在访问日志里有一行 `status=403`，
    既没有 actor 也没有原因 —— 事后查不到"谁在反复试探"。

    只记 403 不记 404：本项目把"不在可见范围内"统一返回 404，
    若 404 也留痕，"id 打错一位"会和"试探别人的单"长得一模一样（见记录层说明）。
    """
    request_id = getattr(request.state, "request_id", None)
    if exc.status_code == 403:
        await record_denied_attempt(
            request_id=request_id,
            actor_id=getattr(request.state, "actor_id", None),
            actor_role=getattr(request.state, "actor_role", None),
            method=request.method,
            path=request.url.path,
            status_code=exc.status_code,
            code=exc.code,
            detail=exc.message,
        )
    # 429 限流带 `Retry-After`（审查 2A.4，2026-12-22）：头给基础设施看，
    # 错误体里的同名字段给前端倒计时用 —— 两处同源，不各算一遍。
    retry_after = getattr(exc, "retry_after_seconds", None)
    headers: dict[str, str] | None = None
    extra: dict[str, object] = {}
    if retry_after is not None:
        headers = {"Retry-After": str(max(1, math.ceil(float(retry_after))))}
        extra["retry_after_seconds"] = round(float(retry_after), 1)
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": {
                "code": exc.code,
                "message": exc.message,
                "request_id": request_id,
                **extra,
            }
        },
        headers=headers,
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """把 FastAPI 默认的 {"detail": [...]} 也统一成 {"error": {...}}。

    前端只认 body.error.message；不统一的话，校验失败时它只会显示兜底文案，
    真正哪里填错了永远看不到。
    """
    errors = exc.errors()
    first = errors[0] if errors else {}
    # loc 形如 ("body", "code")，去掉 "body" 前缀更好读
    location = ".".join(str(part) for part in first.get("loc", ()) if part != "body")
    message = first.get("msg", "请求参数不合法")
    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "VALIDATION_ERROR",
                "message": f"{location}: {message}" if location else message,
                "request_id": getattr(request.state, "request_id", None),
            }
        },
    )


@app.exception_handler(CircuitOpenError)
async def circuit_open_handler(
    request: Request, exc: CircuitOpenError
) -> JSONResponse:
    """熔断打开 → **结构化** 503，而不是裸 500。

    ============================ 为什么不能只返回 503 + 一句话 ============================
    这是 AWS 那篇断路器实践里最有用的一条：裸 503 会被调用方当成"瞬时错误"，
    于是前端重试、模型换个说法再调、脚本加个 while —— 结果是**熔断期间流量反而更高**。
    所以响应体里必须明确三件事：这是什么（`CIRCUIT_OPEN`）、**不要重试**（`retryable: false`）、
    什么时候可以再来（`retry_after_seconds`）。

    状态码仍用 503（"依赖暂不可用"的语义是对的），只是**语义化**了它。
    """
    request_id = getattr(request.state, "request_id", None)
    logger.warning(
        "circuit open request_id=%s path=%s retry_after_seconds=%.1f",
        request_id,
        request.url.path,
        exc.retry_after_seconds,
    )
    return JSONResponse(
        status_code=503,
        content={
            "error": {
                "code": "CIRCUIT_OPEN",
                "message": str(exc),
                "request_id": request_id,
                # 机器可读的"别试了"：前端据此关掉重试按钮，模型据此停止换措辞
                "retryable": False,
                "retry_after_seconds": round(exc.retry_after_seconds, 1),
                "hint": "上游模型连续失败，已暂时停止调用。请不要立即重试，也不要换一种问法再试；稍后再来。",
            }
        },
    )


@app.exception_handler(SQLAlchemyError)
@app.exception_handler(ConnectionError)
@app.exception_handler(socket.gaierror)
@app.exception_handler(TimeoutError)
async def database_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """数据库连接类失败 —— 返回结构化 503，而不是裸 500。

    为什么专挑这几类（实测确认）：asyncpg 在**连接阶段**失败
    （端口没人监听、DNS 解析不了）时，SQLAlchemy 抛的是原始的
    ConnectionRefusedError / gaierror —— 它们是 OSError 的子类，
    **不是** SQLAlchemyError。只接 SQLAlchemyError 的话，数据库没起来时仍然是裸 500。

    ⚠️ 不能整类接 OSError：附件读盘（FileNotFoundError / PermissionError）、
    找不到可执行文件等也是 OSError —— 把它们翻成"数据库暂不可用"会
    把排障方向指错（登记于 2026-12-20 审查）。所以只接**连接类**三支；
    其余 OSError 走通用 500。
    """
    request_id = getattr(request.state, "request_id", None)
    logger.error(
        "database unavailable request_id=%s method=%s path=%s error=%s",
        request_id,
        request.method,
        request.url.path,
        type(exc).__name__,
    )
    return JSONResponse(
        status_code=503,
        content={
            "error": {
                "code": "DATABASE_UNAVAILABLE",
                "message": "数据库暂不可用，请稍后重试",
                "request_id": request_id,
            }
        },
    )


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """兜底：任何未捕获异常都要留下一条带 request_id 的日志。

    注意：注册了这个处理器之后，Starlette 默认的 traceback 日志不会再打，
    所以这里必须自己记 —— 否则出错时日志里什么都搜不到。
    """
    request_id = getattr(request.state, "request_id", None)
    logger.error(
        "unhandled error request_id=%s method=%s path=%s error=%s",
        request_id,
        request.method,
        request.url.path,
        type(exc).__name__,
        exc_info=exc,
    )
    return JSONResponse(
        status_code=500,
        content={
            "error": {
                "code": "INTERNAL_ERROR",
                "message": "服务器内部错误",
                "request_id": request_id,
            }
        },
    )


@app.get("/health/live", tags=["健康检查"])
async def live() -> dict[str, str]:
    """存活检查：只要进程在就返回 ok，不碰数据库。"""
    return {"status": "ok"}


@app.get("/health/ready", tags=["健康检查"])
async def ready() -> dict[str, object]:
    """就绪检查：数据库连不上就返回 503。"""
    try:
        async with SessionFactory() as session:
            await session.execute(text("select 1"))
    except Exception as exc:  # noqa: BLE001 - 就绪检查要吞掉所有异常并如实上报
        logger.warning("ready check failed: %s", exc)
        return JSONResponse(  # type: ignore[return-value]
            status_code=503,
            content={"status": "unavailable", "database": "down"},
        )
    return {"status": "ok", "database": "up"}


@app.get("/health/db", tags=["健康检查"])
async def db_version() -> dict[str, str]:
    """打印数据库与 pgvector 版本，排查环境问题用。"""
    async with SessionFactory() as session:
        version = (await session.execute(text("select version()"))).scalar_one()
        vector = (
            await session.execute(
                text(
                    "select default_version from pg_available_extensions "
                    "where name = 'vector'"
                )
            )
        ).scalar_one_or_none()
    return {"postgres": str(version), "pgvector": str(vector)}


#: AI 依赖探测（H-003）。模块级单例：缓存与单飞状态要跨请求复用。
_ai_probe = AiReadinessProbe()


@app.get("/health/ai", tags=["健康检查"])
async def ai_readiness() -> dict[str, object]:
    """AI 依赖就绪状态（H-003）。

    只做可达性探测（`/api/tags`），**不调用 `/chat` 或 `/api/embed`**；
    返回值不含 URL 与密钥 —— 这个接口是公开的，未登录的“环境自检”也要能看。
    结果在 `AiReadinessProbe` 里缓存 30 秒，避免前端轮询放大成探测风暴。
    """
    return await _ai_probe.snapshot(get_settings())


@app.get("/metrics", include_in_schema=False)
async def prometheus_metrics() -> Response:
    """Prometheus 抓取端点（Stage 2）。

    **故意不挂鉴权、也不进 OpenAPI**：它只给 Prometheus 抓，而 nginx 只反代
    `/api/` 与 `/health/`，所以浏览器和公网拿不到它（见 `frontend/nginx.conf`）。
    真要对外暴露，应该在反代层加"只允许监控网段"，而不是给它配一个密码 ——
    Prometheus 抓取端发不了登录态，配了密码只会让人把密码写进抓取配置。

    队列深度与 Outbox 积压（RISKS #41 的可观测三缺口）在抓取时**实时查库**：
    Worker 不导出 /metrics，跨进程的 Gauge 只有这一条路。
    抓取失败只降级（保留上一刻的值），绝不能让指标端点自己 500。
    """
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.application.coordinators.patrol import PatrolCoordinator
    from app.database import SessionFactory
    from app.infrastructure.metrics import AGENT_TASK_QUEUE, OUTBOX_PENDING

    try:
        async with SessionFactory() as session:
            session_ref: AsyncSession = session
            counts = await PatrolCoordinator(uow=session_ref).queue_counts()
        for status, depth in counts["tasks"].items():
            AGENT_TASK_QUEUE.labels(status=status).set(depth)
        OUTBOX_PENDING.set(counts["outbox_pending"])
    except Exception:  # noqa: BLE001 - 指标端点绝不能因巡检查询失败而 500
        logger.warning("queue metrics unavailable this scrape", exc_info=True)
    return Response(content=render_metrics(), media_type=metrics_content_type())


# ---- 业务路由 ----
# M1 起逐个挂上；每个分组一个文件，见 app/boundaries/http/
app.include_router(auth.router)
app.include_router(catalog.router)
app.include_router(requests_api.router)
app.include_router(control.router)
app.include_router(attachments.router)
app.include_router(approvals.router)
app.include_router(sourcing.router)
app.include_router(fulfillment.router)
app.include_router(settlement.router)
app.include_router(tracking_api.router)
app.include_router(knowledge.router)
app.include_router(ai_metrics.router)
app.include_router(admin.router)
app.include_router(audit.router)
app.include_router(policy.router)
app.include_router(agent_runs.router)
app.include_router(agent_tasks.router)
app.include_router(event_notifications.router)
