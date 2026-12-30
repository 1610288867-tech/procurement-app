"""llama.cpp 系本地模型的受控运行时。

这里只负责三件通用事：版本化模型资产校验/安装、llama-server 进程生命周期、
以及把 llama.cpp 的 OpenAI 兼容端点接到应用协议。默认对话与 embedding
提供商都是本运行时，不设置静默回落到其他模型服务。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import subprocess
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx

from app.config import Settings
from app.domain.embedding import resolve_dim
from app.infrastructure.chat_models import OpenAiCompatibleChat
from app.infrastructure.http_client import shared_http_client

_CHUNK_SIZE = 1024 * 1024
_START_TIMEOUT_SECONDS = 120.0
#: 推理名额的等待上限（秒）。写死不给开关：它决定"排队等多久才放弃"，
#: 不是部署差异（2C.8 / #37，2026-12-22）。之前无限等 —— 队列一卡，
#: HTTP 请求 / 任务 Worker 跟着永远挂起。上界要盖过一次完整 Agent 的
#: 总预算（180 秒）里的模型段，又不能无限；取 120 秒。
ACQUIRE_TIMEOUT_SECONDS = 120.0
#: 模型下载的总超时（秒）。2GB 权重在慢速链路下的宽裕上界；
#: 没有总超时的话，"连接活着但不再吐数据"的半开状态会永久卡住下载并占着安装锁。
_DOWNLOAD_TIMEOUT_SECONDS = 3_600.0


class ModelManifestError(ValueError):
    """模型清单缺失、不安全或资产校验失败。"""


@dataclass(frozen=True)
class ModelManifest:
    """一个不可变模型资产契约；同一文件由 URL、大小和 SHA256 共同钉住。"""

    model_name: str
    url: str
    file_name: str
    expected_bytes: int
    sha256: str
    template: str
    context_length: int
    license: str
    runtime_version: str
    embedding: bool = False
    dimension: int | None = None
    offline_file: str | None = None


def load_manifest(value: Mapping[str, Any]) -> ModelManifest:
    """校验并装载清单。写错字段在这里显式失败，不在运行时静默猜。"""

    required = (
        "model_name",
        "url",
        "file_name",
        "expected_bytes",
        "sha256",
        "template",
        "context_length",
        "license",
        "runtime_version",
    )
    missing = [name for name in required if not value.get(name)]
    if missing:
        raise ModelManifestError(f"模型清单缺少字段：{'、'.join(missing)}")

    expected_bytes = value["expected_bytes"]
    context_length = value["context_length"]
    if not isinstance(expected_bytes, int) or isinstance(expected_bytes, bool) or expected_bytes <= 0:
        raise ModelManifestError("expected_bytes 必须是正整数")
    if not isinstance(context_length, int) or isinstance(context_length, bool) or context_length <= 0:
        raise ModelManifestError("context_length 必须是正整数")

    sha256 = str(value["sha256"]).lower()
    if len(sha256) != 64 or any(character not in "0123456789abcdef" for character in sha256):
        raise ModelManifestError("sha256 必须是 64 位十六进制")

    source = urlparse(str(value["url"]))
    if source.scheme != "https" or not source.netloc:
        raise ModelManifestError("url 必须是 HTTPS 绝对地址")

    file_name = Path(str(value["file_name"])).name
    if file_name != str(value["file_name"]) or not file_name.endswith(".gguf"):
        raise ModelManifestError("file_name 必须是当前目录下的 GGUF 文件名")

    embedding = bool(value.get("embedding", False))
    offline_file = value.get("offline_file")
    if offline_file is not None:
        offline_path = Path(str(offline_file))
        if offline_path.is_absolute() or ".." in offline_path.parts:
            raise ModelManifestError("offline_file 必须是仓库内相对路径")
    dimension = value.get("dimension")
    if embedding:
        if not isinstance(dimension, int) or isinstance(dimension, bool) or dimension <= 0:
            raise ModelManifestError("embedding 清单必须声明正整数 dimension")
    elif dimension is not None:
        raise ModelManifestError("对话模型清单不应声明 dimension")

    return ModelManifest(
        model_name=str(value["model_name"]),
        url=str(value["url"]),
        file_name=file_name,
        expected_bytes=expected_bytes,
        sha256=sha256,
        template=str(value["template"]),
        context_length=context_length,
        license=str(value["license"]),
        runtime_version=str(value["runtime_version"]),
        embedding=embedding,
        dimension=dimension,
        offline_file=str(offline_file) if offline_file is not None else None,
    )


class _RuntimeProcess(Protocol):
    def terminate(self) -> None: ...

    def kill(self) -> None: ...

    async def wait(self) -> int: ...


async def ensure_model_file(
    manifest: ModelManifest,
    models_dir: Path,
    *,
    offline_source: Callable[[], Path | bytes] | None = None,
    downloader: Callable[[str, Path], Awaitable[None]] | None = None,
) -> Path:
    """确保清单资产就位；同一次缺失只允许一个任务安装。"""

    models_dir = Path(models_dir)
    target = models_dir / manifest.file_name
    await asyncio.to_thread(models_dir.mkdir, parents=True, exist_ok=True)
    lock = _install_lock(str(target))
    async with lock:
        previous_error = _failed_installs.get(str(target))
        if previous_error is not None and not target.exists():
            raise previous_error

        if target.exists():
            stamp = _model_stamp(target)
            manifest_stamp = (stamp, manifest.expected_bytes, manifest.sha256)
            if _verified_models.get(str(target)) == manifest_stamp:
                return target
            try:
                await asyncio.to_thread(_verify_model, target, manifest)
                _verified_models[str(target)] = manifest_stamp
                return target
            except ModelManifestError:
                quarantine = target.with_name(f"{target.name}.invalid-{uuid.uuid4().hex}")
                await asyncio.to_thread(os.replace, target, quarantine)
                await asyncio.to_thread(quarantine.unlink)

        temp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        try:
            if offline_source is not None:
                source = await asyncio.to_thread(offline_source)
                if isinstance(source, Path):
                    await asyncio.to_thread(_copy_file, source, temp)
                else:
                    await asyncio.to_thread(temp.write_bytes, source)
            else:
                if downloader is None:
                    downloader = _download_model
                await downloader(manifest.url, temp)
            await asyncio.to_thread(_verify_model, temp, manifest)
            await asyncio.to_thread(os.replace, temp, target)
            _verified_models[str(target)] = (
                _model_stamp(target),
                manifest.expected_bytes,
                manifest.sha256,
            )
            _failed_installs.pop(str(target), None)
            return target
        except Exception as exc:
            with contextlib.suppress(FileNotFoundError):
                await asyncio.to_thread(temp.unlink)
            _failed_installs[str(target)] = exc
            raise


_install_locks: dict[str, asyncio.Lock] = {}
_failed_installs: dict[str, Exception] = {}
_verified_models: dict[str, tuple[tuple[int, int], int, str]] = {}


def _install_lock(key: str) -> asyncio.Lock:
    return _install_locks.setdefault(key, asyncio.Lock())


def _model_stamp(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns


def _copy_file(source: Path, destination: Path) -> None:
    with source.open("rb") as read_handle, destination.open("wb") as write_handle:
        while chunk := read_handle.read(_CHUNK_SIZE):
            write_handle.write(chunk)


def _verify_model(path: Path, manifest: ModelManifest) -> None:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK_SIZE):
            digest.update(chunk)
            size += len(chunk)
    if size != manifest.expected_bytes:
        raise ModelManifestError(
            f"模型大小不符（{path}）：期望 {manifest.expected_bytes}，实际 {size}"
        )
    actual = digest.hexdigest()
    if actual != manifest.sha256:
        raise ModelManifestError(
            f"模型 SHA256 不符（{path}）：期望 {manifest.sha256}，实际 {actual}"
        )


async def _download_model(url: str, destination: Path) -> None:
    client = shared_http_client()
    digest = hashlib.sha256()
    size = 0
    with destination.open("wb") as handle:
        # 共享客户端整体 timeout=None（推理请求自带超时，见 chat_models/embeddings）。
        # 下载这里必须显式给：读超时 30s 抓"连接挂着不吐数据"，总超时按 2GB@1MB/s 的量级给 ——
        # 没有它，半开连接会把这个下载永久卡住，而调用方还握着安装锁。
        async with client.stream("GET", url, timeout=httpx.Timeout(connect=10.0, read=30.0, write=30.0, pool=10.0)) as response:
            response.raise_for_status()
            async with asyncio.timeout(_DOWNLOAD_TIMEOUT_SECONDS):
                async for chunk in response.aiter_bytes(_CHUNK_SIZE):
                    await asyncio.to_thread(handle.write, chunk)
                    digest.update(chunk)
                    size += len(chunk)
    if not size:
        raise ModelManifestError(f"模型下载为空（{url}）")


@dataclass(frozen=True)
class RuntimeSpec:
    """一个独立 llama-server 的启动契约。"""

    key: str
    command: tuple[str, ...]
    port: int | None = None
    env: Mapping[str, str] | None = None
    #: 复用探测的身份线索（2026-12-22 审查 1.5）：/v1/models 返回的模型 id 里
    #: 能对上其中**任意一个**（大小写不敏感的包含匹配）才允许复用端口上的服务。
    #: 清单里放模型名与 gguf 文件名主干两样 —— llama-server 的 models id
    #: 可能是别名也可能是文件路径，两个线索覆盖两种形状。
    identity_hints: tuple[str, ...] = ()


class _AdoptedRuntime:
    """复用外部 llama-server 时的占位句柄：**真进程不归本进程管**。

    Worker 与 API 是两个进程、共享同一对端口（2026-12-22 审查 1.5）：
    后起的一方探测到先起的一方已就位时复用它，但绝不持有对方的进程句柄 ——
    terminate/kill 在这里显式失败而不是静默跳过，谁误调谁露馅。
    """

    returncode: int | None = None

    def terminate(self) -> None:  # pragma: no cover - 只在误用时触发
        raise AssertionError("复用的 llama-server 不归本进程管，禁止 terminate")

    def kill(self) -> None:  # pragma: no cover - 只在误用时触发
        raise AssertionError("复用的 llama-server 不归本进程管，禁止 kill")

    async def wait(self) -> int:
        # 只会随 shutdown 取消监视任务而被中断
        await asyncio.Event().wait()
        return 0


class LlamaCppRuntime:
    """按 key 维护进程级单例；推理调用进入有界队列，停机统一回收。

    `_states` 的值是 `(process, monitor, owned)`：`owned=False` 表示端口上的
    服务是**复用来的外部进程**，shutdown 只停止自己的监视任务、不碰真进程
    （杀掉它会让另一个还活着的应用进程的推理立刻断掉）。
    """

    def __init__(
        self,
        *,
        process_factory: Callable[[RuntimeSpec], Awaitable[Any]] | None = None,
        readiness_probe: Callable[[Any, RuntimeSpec], Awaitable[None]] | None = None,
        max_concurrency: int = 1,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency 至少为 1")
        self._process_factory = process_factory or _create_process
        self._readiness_probe = readiness_probe or _probe_process
        self._max_concurrency = max_concurrency
        # 按 **spec.key 拆信号量**（2C.8 / #37，2026-12-22）：聊天与向量是两个
        # 独立的 llama-server，共享一个名额时一次慢聊天就把 embedding 顶住
        # （文档上传卡死，而聊天那边其实在自己的队列里慢慢跑）。
        # 每把锁一个名额队列，互不阻塞。
        self._semaphores: dict[str, asyncio.Semaphore] = {}
        self._states: dict[str, tuple[Any, asyncio.Task[None], bool]] = {}
        self._start_locks: dict[str, asyncio.Lock] = {}

    def _semaphore_for(self, key: str) -> asyncio.Semaphore:
        semaphore = self._semaphores.get(key)
        if semaphore is None:
            semaphore = asyncio.Semaphore(self._max_concurrency)
            self._semaphores[key] = semaphore
        return semaphore

    def acquire(self, spec: RuntimeSpec) -> AbstractAsyncContextManager[Any]:
        return self._acquire(spec)

    @asynccontextmanager
    async def _acquire(self, spec: RuntimeSpec) -> AsyncIterator[Any]:
        try:
            await asyncio.wait_for(
                self._semaphore_for(spec.key).acquire(),
                timeout=ACQUIRE_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            # 等待要有**明确的**失败（2C.8 / #37）：之前无限等，
            # 队列卡住时调用方（HTTP 请求 / 任务 Worker）跟着永远挂起，
            # 谁也说不清是"还在跑"还是"死锁了"。
            raise RuntimeError(
                f"等待模型推理空闲超时（超过 {ACQUIRE_TIMEOUT_SECONDS:.0f} 秒），"
                "请稍后重试；若持续出现请检查 llama-server 是否卡死"
            ) from None
        try:
            yield await self.ensure_started(spec)
        finally:
            self._semaphore_for(spec.key).release()

    async def ensure_started(self, spec: RuntimeSpec) -> Any:
        lock = self._start_locks.get(spec.key)
        if lock is None:
            lock = asyncio.Lock()
            self._start_locks[spec.key] = lock
        async with lock:
            state = self._states.get(spec.key)
            if state is not None:
                return state[0]
            # 先探后起（2026-12-22 审查 1.5）：另一个应用进程可能已经把
            # 同配置的 llama-server 拉起来了（两个进程共享 8081/8082）。
            # 直接 spawn 会因端口被占而提前退出 —— 那是"功能坏了"的观感。
            # 身份确认（/health + /v1/models 对上模型清单）才复用；
            # 对不上的占用者不复用，让 spawn 自己失败并如实报错。
            adopted = await self._try_adopt(spec)
            if adopted is not None:
                monitor = asyncio.create_task(self._monitor(spec.key, adopted))
                self._states[spec.key] = (adopted, monitor, False)
                return adopted
            process = await self._process_factory(spec)
            try:
                await self._readiness_probe(process, spec)
            except BaseException:
                # 探测失败（超时 / 提前退出 / 网络异常）时必须把已启动的进程收掉：
                # 不收的话它会一直占着端口，下一次重试又起一个进程抢同一端口，
                # 半开的占位者永远没人清理。
                with contextlib.suppress(Exception):
                    process.terminate()
                    await asyncio.wait_for(process.wait(), timeout=5.0)
                raise
            monitor = asyncio.create_task(self._monitor(spec.key, process))
            self._states[spec.key] = (process, monitor, True)
            return process

    async def shutdown(self) -> None:
        states = list(self._states.values())
        self._states.clear()
        owned = [(process, monitor) for process, monitor, is_owned in states if is_owned]
        adopted = [(process, monitor) for process, monitor, is_owned in states if not is_owned]
        for process, _monitor in owned:
            process.terminate()
        for process, monitor in owned:
            try:
                await asyncio.wait_for(process.wait(), timeout=5.0)
            except TimeoutError:
                process.kill()
                await process.wait()
            transport = getattr(process, "_transport", None)
            if transport is not None:
                transport.close()
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)
        for _process, monitor in adopted:
            # 复用的服务不终止（另一个应用进程还在用它），只停自己的监视任务
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)

    async def _try_adopt(self, spec: RuntimeSpec) -> Any | None:
        """端口上已有**确认身份**的 llama-server 时返回复用句柄；否则 None。"""
        if spec.port is None or not spec.identity_hints:
            return None
        client = shared_http_client()
        try:
            health = await client.get(
                f"http://127.0.0.1:{spec.port}/health", timeout=2.0
            )
            if health.status_code != 200:
                return None
            models = await client.get(
                f"http://127.0.0.1:{spec.port}/v1/models", timeout=2.0
            )
            models.raise_for_status()
            payload = models.json()
        except (httpx.HTTPError, ValueError):
            # 探测失败 ≠ 端口空闲：可能正被别的服务占着 —— 不复用，
            # 走 spawn 路径让"端口被占"以进程提前退出的形式显式失败。
            return None
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, list):
            return None
        model_ids = [
            str(item.get("id") or "").lower() for item in data if isinstance(item, dict)
        ]
        for hint in spec.identity_hints:
            normalized = hint.lower()
            if any(normalized in model_id for model_id in model_ids):
                return _AdoptedRuntime()
        return None

    async def _monitor(self, key: str, process: Any) -> None:
        try:
            await process.wait()
        finally:
            self._states.pop(key, None)


#: 子进程环境变量**白名单**（2C.8 / #37，2026-12-22）：llama-server 只需要
#: 这几样就能跑 —— 全量继承会把数据库口令、API 密钥等一并带给子进程
#: （llama-server 由本机 llama.cpp 运行时启动，进程环境对所有能看
#: 进程列表的用户可见）。缺了必需项时用显式默认兜底。
_CHILD_ENV_ALLOWLIST: tuple[str, ...] = (
    "PATH",  # 可执行文件与 CUDA 后端 DLL 的查找
    "SYSTEMROOT",  # Windows：winsock 初始化必需
    "COMSPEC",  # Windows：子进程的 shell 解析
    "TEMP",
    "TMP",  # 临时目录（日志转储等）
    "GGML_BACKEND_PATH",  # 随包 CUDA 后端（显式配置优先，见 _runtime_backend_env）
)


async def _create_process(spec: RuntimeSpec) -> Any:
    environment = {name: os.environ[name] for name in _CHILD_ENV_ALLOWLIST if name in os.environ}
    if spec.env:
        environment.update(spec.env)

    def create() -> subprocess.Popen[bytes]:
        return subprocess.Popen(
            list(spec.command),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=environment,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )

    process = await asyncio.to_thread(create)
    return _ManagedProcess(process)


class _ManagedProcess:
    """包住同步 Popen：阻塞 wait 移出事件循环，启动也移出事件循环。"""

    def __init__(self, process: subprocess.Popen[bytes]) -> None:
        self._process = process

    @property
    def returncode(self) -> int | None:
        return self._process.returncode

    def terminate(self) -> None:
        self._process.terminate()

    def kill(self) -> None:
        self._process.kill()

    async def wait(self) -> int:
        return await asyncio.to_thread(self._process.wait)


async def _probe_process(process: Any, spec: RuntimeSpec) -> None:
    if spec.port is None:
        raise ModelManifestError("llama-server 启动契约必须声明端口")
    client = shared_http_client()
    deadline = time.monotonic() + _START_TIMEOUT_SECONDS
    url = f"http://127.0.0.1:{spec.port}/health"
    while time.monotonic() < deadline:
        if getattr(process, "returncode", None) is not None:
            raise ModelManifestError(f"llama-server 提前退出：code={process.returncode}")
        try:
            # 共享客户端 timeout=None，这里必须单次给：一次探测最多 2 秒，
            # 否则"端口被半开进程占着"会让这次 get 永久挂住、持锁不放。
            response = await client.get(url, timeout=2.0)
            if response.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        await asyncio.sleep(0.1)
    raise ModelManifestError(f"等待 llama-server 健康检查超时：{url}")


_REPO_ROOT = Path(__file__).resolve().parents[3]
_runtime_by_config: dict[tuple[str, str, int, int, str, str], LlamaCppRuntime] = {}


def _manifest_fingerprint(configured: str) -> str:
    """把清单内容纳入 runtime 缓存键；文件缺失仍交给模型工厂显式报错。"""

    path = Path(configured)
    if not path.is_absolute():
        path = Path.cwd() / path
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return f"missing:{configured}"


def shared_llamacpp_runtime(settings: Settings) -> LlamaCppRuntime:
    """进程级共享同一组 llama-server；每个应用进程最多一组运行时。"""

    key = (
        settings.llamacpp_runtime_exe or "",
        settings.llamacpp_models_dir,
        settings.llamacpp_chat_port,
        settings.llamacpp_embedding_port,
        _manifest_fingerprint(settings.llamacpp_chat_manifest),
        _manifest_fingerprint(settings.llamacpp_embedding_manifest),
    )
    runtime = _runtime_by_config.get(key)
    if runtime is None:
        runtime = LlamaCppRuntime(max_concurrency=1)
        _runtime_by_config[key] = runtime
    return runtime


async def shutdown_llamacpp_runtime() -> None:
    """应用 lifespan 停机入口；即使懒加载从未发生也必须安全。"""

    for runtime in list(_runtime_by_config.values()):
        await runtime.shutdown()
    _runtime_by_config.clear()


def _runtime_executable(settings: Settings) -> Path:
    if settings.llamacpp_runtime_exe:
        executable = Path(settings.llamacpp_runtime_exe)
    else:
        executable = _REPO_ROOT / "backend" / ".llamacpp" / "llama-server.exe"
    if not executable.is_file():
        raise ModelManifestError(f"llama.cpp 运行时不存在：{executable}")
    return executable


def _manifest_path(settings: Settings, configured: str) -> Path:
    path = Path(configured)
    if not path.is_absolute():
        path = Path.cwd() / path
    if not path.is_file():
        raise ModelManifestError(f"模型清单不存在：{path}")
    return path


def _runtime_backend_env(executable: Path) -> dict[str, str] | None:
    """让随包分发的 CPU 构建加载同目录 CUDA 后端；显式配置优先。"""
    if os.environ.get("GGML_BACKEND_PATH"):
        return None
    cuda_dir = executable.parent / "cuda_v12"
    cuda_dll = cuda_dir / "ggml-cuda.dll"
    if not cuda_dll.is_file():
        return None
    current_path = os.environ.get("PATH", "")
    path_value = str(cuda_dir) + (os.pathsep + current_path if current_path else "")
    return {"GGML_BACKEND_PATH": str(cuda_dll), "PATH": path_value}


def _offline_source(manifest: ModelManifest) -> Callable[[], Path | bytes] | None:
    if manifest.offline_file is None:
        return None
    path = _REPO_ROOT / manifest.offline_file

    def source() -> Path:
        if not path.is_file():
            raise ModelManifestError(f"离线模型包不存在：{path}")
        return path

    return source


async def build_llamacpp_chat_spec(
    settings: Settings, runtime: LlamaCppRuntime
) -> tuple[ModelManifest, RuntimeSpec]:
    manifest = load_manifest(
        json.loads(
            _manifest_path(settings, settings.llamacpp_chat_manifest).read_text(
                encoding="utf-8"
            )
        )
    )
    executable = _runtime_executable(settings)
    model_path = await ensure_model_file(
        manifest,
        Path(settings.llamacpp_models_dir),
        offline_source=_offline_source(manifest),
    )
    command = (
        str(executable),
        "--host",
        "127.0.0.1",
        "--port",
        str(settings.llamacpp_chat_port),
        "--model",
        str(model_path),
        "--ctx-size",
        str(manifest.context_length),
        "--n-gpu-layers",
        "999",
        "--jinja",
    )
    spec = RuntimeSpec(
        key="llamacpp-chat",
        command=command,
        port=settings.llamacpp_chat_port,
        env=_runtime_backend_env(executable),
        identity_hints=(manifest.model_name, Path(manifest.file_name).stem),
    )
    _ = runtime
    return manifest, spec


async def build_llamacpp_embedding_spec(
    settings: Settings, runtime: LlamaCppRuntime
) -> tuple[ModelManifest, RuntimeSpec]:
    manifest = load_manifest(
        json.loads(
            _manifest_path(settings, settings.llamacpp_embedding_manifest).read_text(
                encoding="utf-8"
            )
        )
    )
    executable = _runtime_executable(settings)
    model_path = await ensure_model_file(
        manifest,
        Path(settings.llamacpp_models_dir),
        offline_source=_offline_source(manifest),
    )
    command = (
        str(executable),
        "--host",
        "127.0.0.1",
        "--port",
        str(settings.llamacpp_embedding_port),
        "--model",
        str(model_path),
        "--ctx-size",
        str(manifest.context_length),
        "--n-gpu-layers",
        "999",
        "--embedding",
        "--pooling",
        "cls",
    )
    spec = RuntimeSpec(
        key="llamacpp-embedding",
        command=command,
        port=settings.llamacpp_embedding_port,
        env=_runtime_backend_env(executable),
        identity_hints=(manifest.model_name, Path(manifest.file_name).stem),
    )
    _ = runtime
    return manifest, spec


class LlamaCppChat(OpenAiCompatibleChat):
    """复用 OpenAI 协议解析，但把进程生命周期与本机执行位置收进适配器。"""

    def __init__(
        self,
        *,
        runtime: LlamaCppRuntime,
        spec: RuntimeSpec,
        model_name: str,
        port: int,
        timeout: float = 180.0,
    ) -> None:
        super().__init__(
            base_url=f"http://127.0.0.1:{port}/v1",
            api_key="llama.cpp-local",
            model=model_name,
            timeout=timeout,
        )
        self._runtime = runtime
        self._spec = spec
        self.execution_location = "local"

    async def stream_turn(self, **kwargs: Any) -> AsyncIterator[Any]:
        async with self._runtime.acquire(self._spec):
            async for result in super().stream_turn(**kwargs):
                yield result

    async def stream(self, **kwargs: Any) -> AsyncIterator[Any]:
        async with self._runtime.acquire(self._spec):
            async for piece in super().stream(**kwargs):
                yield piece


class LlamaCppEmbedding:
    """llama.cpp 的批量 embedding 端点；模型名保持同一向量空间。"""

    def __init__(
        self,
        *,
        runtime: LlamaCppRuntime,
        spec: RuntimeSpec,
        model_name: str,
        port: int,
        timeout: float = 120.0,
        batch_size: int = 32,
    ) -> None:
        self._runtime = runtime
        self._spec = spec
        self._model_name = model_name
        self._port = port
        self._timeout = timeout
        self._batch_size = batch_size
        self.name = model_name
        self.dim = resolve_dim(model_name)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        client = shared_http_client()
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch = list(texts[start : start + self._batch_size])
            async with self._runtime.acquire(self._spec):
                try:
                    response = await client.post(
                        f"http://127.0.0.1:{self._port}/v1/embeddings",
                        json={"model": self._model_name, "input": batch},
                        timeout=self._timeout,
                    )
                    response.raise_for_status()
                except httpx.HTTPError as exc:
                    raise RuntimeError(f"调用 llama.cpp embedding 失败：{exc}") from exc
            vectors.extend(self._parse(response.json(), len(batch)))
        return vectors

    def _parse(self, payload: Mapping[str, Any], expected: int) -> list[list[float]]:
        data = payload.get("data")
        if not isinstance(data, list) or len(data) != expected:
            raise RuntimeError(
                f"llama.cpp embedding 返回形状不符：期望 {expected} 条"
            )
        ordered: dict[int, list[float]] = {}
        for item in data:
            if not isinstance(item, Mapping):
                raise RuntimeError("llama.cpp embedding 返回项不是对象")
            index = item.get("index")
            vector = item.get("embedding")
            if not isinstance(index, int) or not isinstance(vector, list):
                raise RuntimeError("llama.cpp embedding 返回缺少 index/embedding")
            if len(vector) != self.dim:
                raise RuntimeError(
                    f"llama.cpp embedding 维度不符：期望 {self.dim}，实际 {len(vector)}"
                )
            ordered[index] = vector
        if set(ordered) != set(range(expected)):
            raise RuntimeError("llama.cpp embedding 返回 index 不连续")
        return [ordered[index] for index in range(expected)]


def _configured_manifest(settings: Settings, configured_path: str) -> ModelManifest:
    path = Path(configured_path)
    if not path.is_absolute():
        path = Path.cwd() / path
    return load_manifest(json.loads(path.read_text(encoding="utf-8")))


class SettingsLlamaCppChat:
    """同步装配 + 懒构建：不推理就不校验 2GB 权重，也不启动进程。"""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._runtime = shared_llamacpp_runtime(settings)
        self._inner: LlamaCppChat | None = None
        self.name = _configured_manifest(
            settings, settings.llamacpp_chat_manifest
        ).model_name
        self.supports_tools = True
        self.execution_location = "local"
        # 本机推理但确实是模型生成 —— `used_model` 的判据看这个标志，
        # 不看 execution_location（那是"要不要套熔断"的维度）。
        self.is_extractive = False

    async def _model(self) -> LlamaCppChat:
        if self._inner is None:
            _manifest, spec = await build_llamacpp_chat_spec(
                self._settings, self._runtime
            )
            self._inner = LlamaCppChat(
                runtime=self._runtime,
                spec=spec,
                model_name=self.name,
                port=spec.port or 0,
            )
        return self._inner

    async def stream_turn(self, **kwargs: Any) -> AsyncIterator[Any]:
        model = await self._model()
        async for result in model.stream_turn(**kwargs):
            yield result

    async def stream(self, **kwargs: Any) -> AsyncIterator[Any]:
        model = await self._model()
        async for piece in model.stream(**kwargs):
            yield piece


class SettingsLlamaCppEmbedding:
    """同步装配的懒构建 embedding 适配器。"""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._runtime = shared_llamacpp_runtime(settings)
        self._inner: LlamaCppEmbedding | None = None
        manifest = _configured_manifest(
            settings, settings.llamacpp_embedding_manifest
        )
        self.name = manifest.model_name
        self.dim = resolve_dim(self.name)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if self._inner is None:
            _manifest, spec = await build_llamacpp_embedding_spec(
                self._settings, self._runtime
            )
            self._inner = LlamaCppEmbedding(
                runtime=self._runtime,
                spec=spec,
                model_name=self.name,
                port=spec.port or 0,
            )
        return await self._inner.embed(texts)
