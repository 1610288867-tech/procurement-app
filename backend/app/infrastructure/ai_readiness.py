"""AI 依赖就绪探测（H-003）。

只回答一个问题：**配置里的对话模型 / embedding 现在能不能用**。
它不调用推理端点，只做一次带超时的 HTTP 可达性探测；
Ollama 场景额外读 `/api/tags` 判断模型是否已安装。

三条硬约束：

1. **不产生模型调用**：只 GET `base URL` / `/api/tags`，不发 `/chat` 或 `/api/embed`。
   演示现场每 30 秒轮询一次，若每次轮询都推理一次，慢且可能花钱。
2. **不吐敏感配置**：返回值只有布尔、模型名、枚举原因与耗时；**不含 URL 与密钥**。
   这个接口是公开的（未登录的“环境自检”也要能看）。
3. **探测不放大**：TTL + 单飞（同时只有一个请求真的去探测），
   前端轮询再密，后端一个 TTL 窗口内最多发一次外部请求。

`detail` 取值：`ok` / `local` / `not_configured` / `reachable` / `auth_required` /
`model_missing` / `timeout` / `unreachable` / `invalid_url` / `invalid_provider` /
`invalid_response` / `http_5xx`。其中 `reachable` 只表示“服务有 HTTP 响应”，
不代表模型可用；是否可用由 `model_present` 与 `status` 一起表达。
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.config import Settings
from app.infrastructure.llamacpp_runtime import (
    ModelManifest,
    ModelManifestError,
    load_manifest,
)

#: 探测结果缓存时长。与前端 30s 轮询对齐：一个窗口最多一次真探测。
DEFAULT_TTL_SECONDS = 30.0
#: 单次探测超时。现场排障不需要等更久 —— 2 秒还没有响应，就是有问题。
DEFAULT_TIMEOUT_SECONDS = 2.0

#: 公开接口允许出现的字段（白名单：以后加字段要先想清楚会不会泄漏 URL/密钥）。
_DETAIL_VALUES = frozenset(
    {
        "ok",
        "local",
        "not_configured",
        "reachable",
        "auth_required",
        "model_missing",
        "timeout",
        "unreachable",
        "invalid_url",
        "invalid_provider",
        "invalid_response",
    }
)


class AiReadinessProbe:
    """带缓存与单飞的 AI 依赖探测。一个实例挂在应用上复用。"""

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        clock: Any = time.monotonic,
    ) -> None:
        self._transport = transport
        self._ttl = ttl_seconds
        self._timeout = httpx.Timeout(timeout_seconds)
        self._clock = clock
        self._lock = asyncio.Lock()
        self._cache: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}

    async def snapshot(self, settings: Settings) -> dict[str, Any]:
        """返回当前 AI 依赖状态；同一 TTL 窗口内复用上一次探测。"""
        key = (
            settings.knowledge_llm_base_url,
            settings.knowledge_llm_model,
            bool(settings.knowledge_llm_api_key),
            settings.knowledge_embedding_provider,
            settings.knowledge_embedding_base_url,
            settings.knowledge_embedding_model,
        )
        async with self._lock:
            now = self._clock()
            cached = self._cache.get(key)
            if cached is not None and now - cached[0] < self._ttl:
                payload = dict(cached[1])
                payload["cached"] = True
                return payload

            payload = await self._probe(settings)
            self._cache[key] = (now, payload)
            result = dict(payload)
            result["cached"] = False
            return result

    async def _probe(self, settings: Settings) -> dict[str, Any]:
        async with httpx.AsyncClient(
            transport=self._transport, timeout=self._timeout
        ) as client:
            llm = await self._probe_llm(client, settings)
            embedding = await self._probe_embedding(client, settings)

        degraded = any(_is_degraded(item) for item in (llm, embedding))
        return {
            "status": "degraded" if degraded else "ok",
            "checked_at": datetime.now(UTC).isoformat(),
            "llm": llm,
            "embedding": embedding,
        }

    async def _probe_llm(
        self, client: httpx.AsyncClient, settings: Settings
    ) -> dict[str, Any]:
        if settings.knowledge_llm_provider == "llamacpp":
            reachable, present, detail, model_name = _llamacpp_asset_state(
                settings, settings.llamacpp_chat_manifest
            )
            return {
                "configured": True,
                "mode": "local",
                "model": model_name,
                "reachable": reachable,
                "model_present": present,
                "detail": detail,
                "latency_ms": None,
            }
        configured = bool(
            settings.knowledge_llm_base_url
            and settings.knowledge_llm_api_key
            and settings.knowledge_llm_model
        )
        if not configured:
            return {
                "configured": False,
                "mode": "local",
                "model": None,
                "reachable": None,
                "model_present": None,
                "detail": "not_configured",
                "latency_ms": None,
            }
        return await self._probe_tags(
            client,
            base_url=settings.knowledge_llm_base_url,
            model=settings.knowledge_llm_model,
            extra={"configured": True, "mode": "remote"},
        )

    async def _probe_embedding(
        self, client: httpx.AsyncClient, settings: Settings
    ) -> dict[str, Any]:
        provider = (settings.knowledge_embedding_provider or "").strip().lower()
        base = {
            "configured": True,
            "provider": provider or "unknown",
            "model": settings.knowledge_embedding_model or None,
        }
        if provider == "local":
            return {
                **base,
                "reachable": True,
                "model_present": True,
                "detail": "local",
                "latency_ms": None,
            }
        if provider == "llamacpp":
            reachable, present, detail, model_name = _llamacpp_asset_state(
                settings, settings.llamacpp_embedding_manifest
            )
            return {
                **base,
                "model": model_name,
                "reachable": reachable,
                "model_present": present,
                "detail": detail,
                "latency_ms": None,
            }
        if provider != "ollama":
            return {
                **base,
                "reachable": False,
                "model_present": None,
                "detail": "invalid_provider",
                "latency_ms": None,
            }
        return await self._probe_tags(
            client,
            base_url=settings.knowledge_embedding_base_url,
            model=settings.knowledge_embedding_model,
            extra=base,
        )

    async def _probe_tags(
        self,
        client: httpx.AsyncClient,
        *,
        base_url: str | None,
        model: str | None,
        extra: dict[str, Any],
    ) -> dict[str, Any]:
        """探测 Ollama 风格 `/api/tags`；非 Ollama 服务只看“有没有 HTTP 响应”。"""
        origin = _origin(base_url or "")
        if origin is None:
            return {
                **extra,
                "model": model or None,
                "reachable": False,
                "model_present": None,
                "detail": "invalid_url",
                "latency_ms": None,
            }

        started = time.perf_counter()
        try:
            response = await client.get(f"{origin}/api/tags")
        except httpx.TimeoutException:
            return {
                **extra,
                "model": model or None,
                "reachable": False,
                "model_present": None,
                "detail": "timeout",
                "latency_ms": None,
            }
        except httpx.HTTPError:
            # 连接被拒 / DNS 失败 / 传输层错误：统一按不可达上报，
            # 具体异常类型对使用者没有意义（他只需要知道“去不了”）。
            return {
                **extra,
                "model": model or None,
                "reachable": False,
                "model_present": None,
                "detail": "unreachable",
                "latency_ms": None,
            }

        latency_ms = int((time.perf_counter() - started) * 1000)
        status = response.status_code
        if status == 200:
            names = _model_names(response)
            if names is None:
                return {
                    **extra,
                    "model": model or None,
                    "reachable": True,
                    "model_present": None,
                    "detail": "invalid_response",
                    "latency_ms": latency_ms,
                }
            present = _model_in(names, model or "")
            return {
                **extra,
                "model": model or None,
                "reachable": True,
                "model_present": present,
                "detail": "ok" if present else "model_missing",
                "latency_ms": latency_ms,
            }
        if status in (401, 403):
            # 没带密钥访问 tags 会 401；能收到响应就说明“服务可达”，
            # 模型是否存在交给真实调用去判断（这里不猜）。
            return {
                **extra,
                "model": model or None,
                "reachable": True,
                "model_present": None,
                "detail": "auth_required",
                "latency_ms": latency_ms,
            }
        if status == 404:
            # 云端 OpenAI 兼容服务通常没有 `/api/tags`。404 = 主机可达。
            return {
                **extra,
                "model": model or None,
                "reachable": True,
                "model_present": None,
                "detail": "reachable",
                "latency_ms": latency_ms,
            }
        if status >= 500:
            return {
                **extra,
                "model": model or None,
                "reachable": True,
                "model_present": None,
                "detail": f"http_{status}",
                "latency_ms": latency_ms,
            }
        return {
            **extra,
            "model": model or None,
            "reachable": True,
            "model_present": None,
            "detail": "reachable",
            "latency_ms": latency_ms,
        }


def _origin(base_url: str) -> str | None:
    """`http://h:11434/v1` → `http://h:11434`（tags 在根路径，不在 `/v1` 下）。"""
    parts = urlsplit((base_url or "").strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return f"{parts.scheme}://{parts.netloc}"


def _llamacpp_asset_state(
    settings: Settings, configured_manifest: str
) -> tuple[bool, bool | None, str, str | None]:
    """启动前静态检查清单、运行时与权重大小；不加载模型、不调用推理。"""

    try:
        manifest_path = Path(configured_manifest)
        if not manifest_path.is_absolute():
            manifest_path = Path.cwd() / manifest_path
        manifest: ModelManifest = load_manifest(
            json.loads(manifest_path.read_text(encoding="utf-8"))
        )
        executable = (
            Path(settings.llamacpp_runtime_exe)
            if settings.llamacpp_runtime_exe
            else Path(__file__).resolve().parents[2]
            / ".llamacpp"
            / "llama-server.exe"
        )
        models_dir = Path(settings.llamacpp_models_dir)
        if not models_dir.is_absolute():
            models_dir = Path.cwd() / models_dir
        weight = models_dir / manifest.file_name
        if not executable.is_file():
            return False, False, "unreachable", manifest.model_name
        if not weight.is_file() or weight.stat().st_size != manifest.expected_bytes:
            return False, False, "model_missing", manifest.model_name
        return True, True, "ok", manifest.model_name
    except (ModelManifestError, OSError, ValueError):
        return False, None, "invalid_response", None


def _model_names(response: httpx.Response) -> list[str] | None:
    try:
        payload = response.json()
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    rows = payload.get("models")
    if not isinstance(rows, list):
        return None
    names: list[str] = []
    for row in rows:
        if isinstance(row, dict) and isinstance(row.get("name"), str):
            # `:latest` 只是标签；配置里通常不写它。
            names.append(row["name"].split(":", 1)[0])
    return names


def _model_in(names: list[str], model: str) -> bool:
    wanted = (model or "").split(":", 1)[0]
    return bool(wanted) and wanted in names


def _is_degraded(item: dict[str, Any]) -> bool:
    if item.get("configured") is False:
        # 没配模型 = 走本地兜底，这是**合法状态**，不是降级。
        return False
    if item.get("reachable") is False or item.get("model_present") is False:
        return True
    detail = str(item.get("detail") or "")
    return detail == "invalid_url" or detail.startswith("http_5")


def detail_label(detail: str) -> str:
    """把枚举翻成给用户看的一句话（前端也可直接用 `detail`，这里给后端自测）。"""
    labels = {
        "ok": "可达",
        "local": "本地",
        "not_configured": "未配置",
        "reachable": "可达",
        "auth_required": "可达（需要密钥）",
        "model_missing": "模型未安装",
        "timeout": "超时",
        "unreachable": "不可达",
        "invalid_url": "地址无效",
        "invalid_provider": "提供方无效",
        "invalid_response": "响应无法解析",
    }
    if detail in labels:
        return labels[detail]
    if detail.startswith("http_5"):
        return "服务端错误"
    return detail


#: 公开接口的字段白名单校验用；测试里也用它守“不泄漏 URL/密钥”。
PUBLIC_DETAIL_VALUES = _DETAIL_VALUES
