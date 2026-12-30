"""llama.cpp 本地运行时的通用契约测试。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.application.ports import ChatMessage
from app.boundaries.http.knowledge import _chat_model, _embedder
from app.boundaries.http.policy import policy_chat_model
from app.config import Settings
from app.infrastructure.llamacpp_runtime import (
    LlamaCppRuntime,
    ModelManifest,
    RuntimeSpec,
    build_llamacpp_chat_spec,
    build_llamacpp_embedding_spec,
    ensure_model_file,
    load_manifest,
    shared_llamacpp_runtime,
    shutdown_llamacpp_runtime,
)

pytestmark = pytest.mark.unit


def _manifest(tmp_path: Path, **overrides: Any) -> ModelManifest:
    values: dict[str, Any] = {
        "model_name": "test-chat",
        "url": "https://models.example.test/test-chat.gguf",
        "file_name": "test-chat.gguf",
        "expected_bytes": 8,
        "sha256": hashlib.sha256(b"weights!").hexdigest(),
        "template": "{{ .Prompt }}",
        "context_length": 512,
        "license": "Apache-2.0",
        "runtime_version": "llama.cpp 0.5.0",
        "embedding": False,
        "dimension": None,
    }
    values.update(overrides)
    return load_manifest(values)


def test_manifest_rejects_incomplete_or_unsafe_source() -> None:
    with pytest.raises(ValueError, match="context_length"):
        load_manifest(
            {
                "model_name": "test",
                "url": "https://example.test/a.gguf",
                "file_name": "a.gguf",
                "expected_bytes": 1,
                "sha256": "0" * 64,
                "template": "x",
                "context_length": 0,
                "license": "MIT",
                "runtime_version": "0.1",
            }
        )
    with pytest.raises(ValueError, match="file_name"):
        _manifest(Path("."), file_name="../escape.gguf")


async def test_manifest_offline_seed_is_verified_once_and_reused(tmp_path: Path) -> None:
    source = b"weights!"
    copied = await ensure_model_file(
        _manifest(tmp_path), tmp_path, offline_source=lambda: source
    )
    assert copied.read_bytes() == source

    calls = 0

    def failing_source() -> bytes:
        nonlocal calls
        calls += 1
        return b"replacement"

    again = await ensure_model_file(
        _manifest(tmp_path), tmp_path, offline_source=failing_source
    )
    assert calls == 0
    assert again == copied
    assert again.read_bytes() == source


async def test_existing_model_hash_is_cached_until_file_or_manifest_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = b"weights!"
    target = await ensure_model_file(
        _manifest(tmp_path), tmp_path, offline_source=lambda: source
    )

    import app.infrastructure.llamacpp_runtime as runtime_module

    verify_calls = 0
    real_verify = runtime_module._verify_model

    def counted_verify(path: Path, manifest: ModelManifest) -> None:
        nonlocal verify_calls
        verify_calls += 1
        real_verify(path, manifest)

    monkeypatch.setattr(runtime_module, "_verify_model", counted_verify)
    reused = await ensure_model_file(
        _manifest(tmp_path), tmp_path, offline_source=lambda: source
    )
    assert reused == target
    assert verify_calls == 0, "同一文件与清单重复 ensure 不得再做全文件 SHA256"

    target.write_bytes(b"weights@")
    stat = target.stat()
    os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    with pytest.raises(ValueError, match="SHA256"):
        await ensure_model_file(
            _manifest(tmp_path), tmp_path, offline_source=lambda: b"changed!"
        )
    assert verify_calls == 2, "损坏目标与新离线源都必须重新校验"


async def test_model_install_singleflights_and_cleans_failed_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = _manifest(tmp_path)
    release = asyncio.Event()
    downloads: list[bytes] = []

    async def downloader(url: str, destination: Path) -> None:
        assert url == manifest.url
        await release.wait()
        destination.write_bytes(b"broken!!")
        downloads.append(b"broken!!")

    first = asyncio.create_task(
        ensure_model_file(manifest, tmp_path, downloader=downloader)
    )
    second = asyncio.create_task(
        ensure_model_file(manifest, tmp_path, downloader=downloader)
    )
    release.set()
    with pytest.raises(ValueError, match="SHA256"):
        await asyncio.gather(first, second)
    assert downloads == [b"broken!!"]
    assert list(tmp_path.glob("*.tmp")) == []
    assert not (tmp_path / manifest.file_name).exists()


class FakeProcess:
    def __init__(self, spec: RuntimeSpec) -> None:
        self.spec = spec
        self.terminated = False
        self.waited = False
        self._stopped = asyncio.Event()

    async def wait(self) -> int:
        await self._stopped.wait()
        self.waited = True
        return 0

    def terminate(self) -> None:
        self.terminated = True
        self._stopped.set()

    def kill(self) -> None:
        self.terminated = True
        self._stopped.set()


async def test_runtime_is_lazy_singleton_and_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    processes: list[FakeProcess] = []
    inside = asyncio.Event()
    leave = asyncio.Event()

    async def fake_factory(spec: RuntimeSpec) -> FakeProcess:
        process = FakeProcess(spec)
        processes.append(process)
        return process

    async def probe(process: FakeProcess, spec: RuntimeSpec) -> None:
        inside.set()
        await leave.wait()

    runtime = LlamaCppRuntime(
        process_factory=fake_factory,
        readiness_probe=probe,
        max_concurrency=1,
    )
    spec = RuntimeSpec(key="chat", command=("llama-server", "--port", "0"))

    async def use() -> str:
        async with runtime.acquire(spec):
            return "ok"

    first = asyncio.create_task(use())
    await inside.wait()
    second = asyncio.create_task(use())
    await asyncio.sleep(0)
    assert not second.done()
    leave.set()
    assert await asyncio.gather(first, second) == ["ok", "ok"]
    assert len(processes) == 1

    await runtime.shutdown()
    assert processes[0].terminated
    assert processes[0].waited


class _RuntimeStub:
    def __init__(self) -> None:
        self.started = 0

    async def ensure_started(self, spec: RuntimeSpec) -> FakeProcess:
        self.started += 1
        return FakeProcess(spec)

    @asynccontextmanager
    async def acquire(self, spec: RuntimeSpec) -> AsyncIterator[FakeProcess]:
        yield await self.ensure_started(spec)


async def test_chat_adapter_streams_with_runtime_and_declares_local_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["payload"] = json.loads(request.content)
        lines = [
            'data: {"choices":[{"delta":{"content":"安全"}}]}',
            'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_1","function":{"name":"search_policy","arguments":"{}"}}]}}]}',
            'data: {"choices":[],"usage":{"prompt_tokens":7,"completion_tokens":3}}',
        ]
        body = ("\n\n".join(lines) + "\n\n").encode()
        return httpx.Response(
            200, content=body, headers={"Content-Type": "text/event-stream"}
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(
        "app.infrastructure.chat_models.shared_http_client", lambda: client
    )
    runtime = _RuntimeStub()
    spec = RuntimeSpec(key="chat", command=("llama-server",))
    from app.infrastructure.llamacpp_runtime import LlamaCppChat

    model = LlamaCppChat(
        runtime=runtime, spec=spec, model_name="test-chat", port=54321
    )
    assert model.supports_tools is True
    assert model.execution_location == "local"

    turns = [
        turn
        async for turn in model.stream_turn(
            messages=[ChatMessage(role="user", content="查制度")],
            tools=[{"type": "function", "function": {"name": "search_policy"}}],
        )
    ]
    assert runtime.started == 1
    assert turns[0].text == "安全"
    assert turns[0].tool_calls[0].name == "search_policy"
    assert captured["url"] == "http://127.0.0.1:54321/v1/chat/completions"
    assert captured["payload"]["tools"][0]["function"]["name"] == "search_policy"
    await client.aclose()


async def test_embedding_adapter_uses_same_model_name_and_batch_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        requests.append(payload)
        inputs = payload["input"]
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": index, "embedding": [float(index)] * 512}
                    for index in range(len(inputs))
                ]
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(
        "app.infrastructure.llamacpp_runtime.shared_http_client", lambda: client
    )
    runtime = _RuntimeStub()
    spec = RuntimeSpec(key="embedding", command=("llama-server", "--embedding"))
    from app.infrastructure.llamacpp_runtime import LlamaCppEmbedding

    embedder = LlamaCppEmbedding(
        runtime=runtime,
        spec=spec,
        model_name="quentinz/bge-small-zh-v1.5",
        port=54322,
    )
    assert embedder.name == "quentinz/bge-small-zh-v1.5"
    assert embedder.dim == 512
    vectors = await embedder.embed(["一", "二", "三"])
    assert len(vectors) == 3
    assert requests[0]["input"] == ["一", "二", "三"]
    assert runtime.started == 1
    await client.aclose()


def test_bundled_model_manifests_pin_3b_and_bge_assets() -> None:
    root = Path(__file__).parents[1] / "config" / "models"
    chat = load_manifest(json.loads((root / "qwen2.5-3b-instruct-q4km.json").read_text("utf-8")))
    chat_7b = load_manifest(
        json.loads((root / "qwen2.5-7b-instruct-q4km.json").read_text("utf-8"))
    )
    embedding = load_manifest(
        json.loads((root / "bge-small-zh-v1.5.json").read_text("utf-8"))
    )

    assert chat.expected_bytes == 2_104_932_768
    assert chat.context_length == 16_384
    assert chat.url.startswith("https://")
    assert len(chat.sha256) == 64
    assert chat_7b.model_name == "qwen2.5-7b-instruct-q4km"
    assert chat_7b.expected_bytes == 4_683_073_472
    assert chat_7b.sha256 == (
        "0893e4b23aa0c989bb33e8c3351e1d2517d70374bc9bfe0ab2fc9f5300848e78"
    )
    assert chat_7b.context_length == 16_384
    assert chat_7b.url.startswith("https://")
    assert embedding.embedding is True
    assert embedding.dimension == 512
    assert embedding.model_name == "quentinz/bge-small-zh-v1.5"


def test_bundled_model_manifest_pins_qwen3_4b_asset() -> None:
    root = Path(__file__).parents[1] / "config" / "models"
    chat = load_manifest(
        json.loads((root / "qwen3-4b-instruct-2507-q4km.json").read_text("utf-8"))
    )

    assert chat.model_name == "qwen3-4b-instruct-2507-q4km"
    assert chat.expected_bytes == 2_497_281_120
    assert chat.sha256 == (
        "3605803b982cb64aead44f6c1b2ae36e3acdb41d8e46c8a94c6533bc4c67e597"
    )
    assert chat.context_length == 16_384
    assert chat.license == "Apache-2.0"
    assert chat.url.startswith("https://")
    assert chat.embedding is False


async def test_runtime_specs_auto_enable_bundled_cuda_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / "llama-server.exe"
    executable.write_bytes(b"runtime")
    cuda_dir = tmp_path / "cuda_v12"
    cuda_dir.mkdir()
    (cuda_dir / "ggml-cuda.dll").write_bytes(b"dll")
    model = tmp_path / "model.gguf"
    model.write_bytes(b"weights")
    settings = Settings(
        llamacpp_runtime_exe=str(executable),
        llamacpp_models_dir=str(tmp_path / "models"),
        llamacpp_chat_port=18181,
        llamacpp_embedding_port=18182,
    )
    monkeypatch.delenv("GGML_BACKEND_PATH", raising=False)

    async def fake_ensure(
        manifest: ModelManifest,
        models_dir: Path,
        **kwargs: object,
    ) -> Path:
        return model

    monkeypatch.setattr(
        "app.infrastructure.llamacpp_runtime.ensure_model_file", fake_ensure
    )
    _chat_manifest, chat = await build_llamacpp_chat_spec(
        settings, shared_llamacpp_runtime(settings)
    )
    _embedding_manifest, embedding = await build_llamacpp_embedding_spec(
        settings, shared_llamacpp_runtime(settings)
    )

    expected_dll = str(cuda_dir / "ggml-cuda.dll")
    assert chat.env is not None
    assert chat.env["GGML_BACKEND_PATH"] == expected_dll
    assert chat.env["PATH"].startswith(str(cuda_dir) + os.pathsep)
    assert embedding.env == chat.env

    monkeypatch.setenv("GGML_BACKEND_PATH", "custom-backend.dll")
    _chat_manifest, explicit = await build_llamacpp_chat_spec(
        settings, shared_llamacpp_runtime(settings)
    )
    assert explicit.env is None


async def test_runtime_specs_use_verified_weights_and_local_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / "llama-server.exe"
    executable.write_bytes(b"runtime")
    model = tmp_path / "model.gguf"
    model.write_bytes(b"weights")
    settings = Settings(
        llamacpp_runtime_exe=str(executable),
        llamacpp_models_dir=str(tmp_path / "models"),
        llamacpp_chat_port=18081,
        llamacpp_embedding_port=18082,
    )

    async def fake_ensure(
        manifest: ModelManifest,
        models_dir: Path,
        **kwargs: object,
    ) -> Path:
        return model

    monkeypatch.setattr(
        "app.infrastructure.llamacpp_runtime.ensure_model_file", fake_ensure
    )
    _chat_manifest, chat = await build_llamacpp_chat_spec(
        settings, shared_llamacpp_runtime(settings)
    )
    _embedding_manifest, embedding = await build_llamacpp_embedding_spec(
        settings, shared_llamacpp_runtime(settings)
    )

    assert chat.port == 18081
    assert "--jinja" in chat.command
    assert "--ctx-size" in chat.command
    assert embedding.port == 18082
    assert "--embedding" in embedding.command
    assert shared_llamacpp_runtime(settings) is shared_llamacpp_runtime(settings)


async def test_shared_runtime_key_changes_with_model_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / "llama-server.exe"
    executable.write_bytes(b"runtime")
    chat_a = tmp_path / "chat-a.json"
    chat_b = tmp_path / "chat-b.json"
    embedding = tmp_path / "embedding.json"
    chat_a.write_text("{}", encoding="utf-8")
    chat_b.write_text("different", encoding="utf-8")
    embedding.write_text("embedding", encoding="utf-8")

    def settings_for(chat_manifest: Path, port: int) -> Settings:
        return Settings(
            llamacpp_runtime_exe=str(executable),
            llamacpp_models_dir=str(tmp_path / "models"),
            llamacpp_chat_manifest=str(chat_manifest),
            llamacpp_embedding_manifest=str(embedding),
            llamacpp_chat_port=port,
            llamacpp_embedding_port=port + 1,
        )

    runtime_a = shared_llamacpp_runtime(settings_for(chat_a, 19081))
    runtime_b = shared_llamacpp_runtime(settings_for(chat_b, 19081))
    try:
        assert runtime_a is not runtime_b, (
            "换模型清单后不得复用旧模型进程的 runtime"
        )
        assert runtime_a is shared_llamacpp_runtime(settings_for(chat_a, 19081))
    finally:
        await shutdown_llamacpp_runtime()


async def test_process_factory_supports_selector_loop_without_async_subprocess() -> None:
    from app.infrastructure.llamacpp_runtime import _create_process

    executable = (
        Path(__file__).parents[1] / ".llamacpp" / "llama-server.exe"
    )
    process = await _create_process(
        RuntimeSpec(key="version", command=(str(executable), "--version"))
    )
    code = await process.wait()
    assert code == 0
    assert process.returncode == 0


def test_process_factory_works_when_uvicorn_uses_selector_loop() -> None:
    """run-api 的 Windows Selector loop 不能 create_subprocess_exec。"""

    from app.infrastructure.llamacpp_runtime import _create_process

    executable = Path(__file__).parents[1] / ".llamacpp" / "llama-server.exe"
    policy = asyncio.WindowsSelectorEventLoopPolicy()
    previous = asyncio.get_event_loop_policy()
    asyncio.set_event_loop_policy(policy)
    try:

        async def run() -> int:
            process = await _create_process(
                RuntimeSpec(key="selector", command=(str(executable), "--version"))
            )
            return await process.wait()

        assert asyncio.run(run()) == 0
    finally:
        asyncio.set_event_loop_policy(previous)


async def test_application_can_shutdown_shared_runtime() -> None:
    settings = Settings(llamacpp_runtime_exe="unused")
    runtime = shared_llamacpp_runtime(settings)
    process = FakeProcess(RuntimeSpec(key="probe", command=("fake",)))
    monitor = asyncio.create_task(runtime._monitor("probe", process))
    runtime._states["probe"] = (process, monitor, True)

    await shutdown_llamacpp_runtime()

    assert process.terminated
    assert process.waited


# ============================ 复用探测（审查 1.5，2026-12-22） ============================


async def test_ensure_started_adopts_verified_runtime_without_spawning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """端口上已有 /health 200 且模型身份对得上的服务 → 复用，不再 spawn。

    API 与 Worker 是两个进程、共用 8081/8082：后起的一方必须复用先起的，
    否则 spawn 撞端口以"提前退出"收场，看起来像功能坏了。
    """
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200)
        return httpx.Response(
            200, json={"data": [{"id": "Qwen3-4B-Instruct-2507-Q4_K_M"}]}
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(
        "app.infrastructure.llamacpp_runtime.shared_http_client", lambda: client
    )

    spawned: list[FakeProcess] = []

    async def factory(spec: RuntimeSpec) -> FakeProcess:
        spawned.append(FakeProcess(spec))
        return spawned[-1]

    runtime = LlamaCppRuntime(process_factory=factory)
    spec = RuntimeSpec(
        key="llamacpp-chat",
        command=("llama-server",),
        port=8081,
        identity_hints=("qwen3-4b-instruct-2507-q4km", "Qwen3-4B-Instruct-2507-Q4_K_M"),
    )
    handle = await runtime.ensure_started(spec)
    assert spawned == [], "身份确认的复用不得再 spawn 第二个进程"
    from app.infrastructure.llamacpp_runtime import _AdoptedRuntime

    assert isinstance(handle, _AdoptedRuntime)

    # shutdown 只停监视任务，绝不 terminate 复用的服务
    #（_AdoptedRuntime.terminate 被设计成一调用就断言失败 —— 没抛就是没调）
    await runtime.shutdown()
    await client.aclose()


async def test_ensure_started_refuses_occupant_with_wrong_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """端口上的服务模型身份对不上 → 不复用；spawn 撞端口提前退出并如实报错。"""
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200)
        return httpx.Response(200, json={"data": [{"id": "some-other-model"}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(
        "app.infrastructure.llamacpp_runtime.shared_http_client", lambda: client
    )

    class PortBlockedProcess:
        """模拟 spawn 后因端口被占立即退出的 llama-server。"""

        def __init__(self) -> None:
            self.returncode = 1
            self.terminated = False

        def terminate(self) -> None:
            self.terminated = True

        def kill(self) -> None:
            self.terminated = True

        async def wait(self) -> int:
            return 1

    created: list[PortBlockedProcess] = []

    async def factory(spec: RuntimeSpec) -> PortBlockedProcess:
        process = PortBlockedProcess()
        created.append(process)
        return process

    runtime = LlamaCppRuntime(process_factory=factory)
    spec = RuntimeSpec(
        key="llamacpp-chat",
        command=("llama-server",),
        port=8081,
        identity_hints=("qwen3-4b-instruct-2507-q4km",),
    )
    from app.infrastructure.llamacpp_runtime import ModelManifestError

    with pytest.raises(ModelManifestError, match="提前退出"):
        await runtime.ensure_started(spec)
    assert created and created[0].terminated, "探测失败必须收掉自己拉起的子进程"
    await client.aclose()


async def test_shutdown_leaves_adopted_runtime_alone() -> None:
    """shutdown 对复用句柄只取消监视：不 terminate、不 kill 真进程。"""
    spawned: list[FakeProcess] = []

    async def factory(spec: RuntimeSpec) -> FakeProcess:
        process = FakeProcess(spec)
        spawned.append(process)
        return process

    runtime = LlamaCppRuntime(process_factory=factory)

    async def instant_probe(process: FakeProcess, spec: RuntimeSpec) -> None:
        return None

    runtime._readiness_probe = instant_probe
    owned = await runtime.ensure_started(RuntimeSpec(key="owned", command=("x",)))
    adopted_handle = _AdoptedRuntimeGuard()
    monitor = asyncio.create_task(runtime._monitor("adopted", adopted_handle))
    runtime._states["adopted"] = (adopted_handle, monitor, False)

    await runtime.shutdown()

    assert owned.terminated, "自有进程照常回收"
    assert adopted_handle.termination_attempts == 0, "复用的服务不许碰"


class _AdoptedRuntimeGuard:
    """记录 terminate/kill 调用的假复用句柄。"""

    def __init__(self) -> None:
        self.termination_attempts = 0
        self._stopped = asyncio.Event()

    returncode: int | None = None

    def terminate(self) -> None:
        self.termination_attempts += 1

    def kill(self) -> None:
        self.termination_attempts += 1

    async def wait(self) -> int:
        await self._stopped.wait()
        return 0


async def test_knowledge_factories_select_llamacpp_without_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / "llama-server.exe"
    executable.write_bytes(b"runtime")
    model = tmp_path / "model.gguf"
    model.write_bytes(b"weights")
    settings = Settings(
        knowledge_llm_provider="llamacpp",
        knowledge_embedding_provider="llamacpp",
        llamacpp_runtime_exe=str(executable),
        llamacpp_models_dir=str(tmp_path / "models"),
    )
    monkeypatch.setattr("app.boundaries.http.knowledge.get_settings", lambda: settings)

    async def fake_ensure(
        manifest: ModelManifest,
        models_dir: Path,
        **kwargs: object,
    ) -> Path:
        return model

    monkeypatch.setattr(
        "app.infrastructure.llamacpp_runtime.ensure_model_file", fake_ensure
    )
    chat = _chat_model()
    embedder = _embedder()

    from app.infrastructure.llamacpp_runtime import (
        SettingsLlamaCppChat,
        SettingsLlamaCppEmbedding,
    )

    assert isinstance(chat, SettingsLlamaCppChat)
    assert chat.execution_location == "local"
    assert isinstance(embedder, SettingsLlamaCppEmbedding)
    assert embedder.name == "quentinz/bge-small-zh-v1.5"
    await shutdown_llamacpp_runtime()


async def test_policy_factory_selects_llamacpp_without_remote_resilience(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / "llama-server.exe"
    executable.write_bytes(b"runtime")
    model = tmp_path / "model.gguf"
    model.write_bytes(b"weights")
    settings = Settings(
        knowledge_llm_provider="llamacpp",
        knowledge_llm_base_url="http://127.0.0.1:11434/v1",
        knowledge_llm_api_key="unused",
        knowledge_llm_model="unused",
        llamacpp_runtime_exe=str(executable),
        llamacpp_models_dir=str(tmp_path / "models"),
    )
    monkeypatch.setattr("app.boundaries.http.policy.get_settings", lambda: settings)

    async def fake_ensure(
        manifest: ModelManifest,
        models_dir: Path,
        **kwargs: object,
    ) -> Path:
        return model

    monkeypatch.setattr(
        "app.infrastructure.llamacpp_runtime.ensure_model_file", fake_ensure
    )
    model_port = policy_chat_model()
    from app.infrastructure.llamacpp_runtime import SettingsLlamaCppChat
    from app.infrastructure.resilient_chat import ResilientChatModel

    assert isinstance(model_port, SettingsLlamaCppChat)
    assert not isinstance(model_port, ResilientChatModel)
    await shutdown_llamacpp_runtime()


async def test_acquire_timeout_raises_a_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """等待推理名额超时要给**明确的**错（2C.8 / #37，2026-12-22）。

    之前无限等：名额被占住时调用方永远挂起，HTTP 请求与任务 Worker
    一起卡死，谁也说不清是"还在跑"还是"死锁了"。
    """
    async def factory(spec: RuntimeSpec) -> FakeProcess:
        return FakeProcess(spec)

    async def probe(process: FakeProcess, spec: RuntimeSpec) -> None:
        return None

    monkeypatch.setattr(
        "app.infrastructure.llamacpp_runtime.ACQUIRE_TIMEOUT_SECONDS", 0.05
    )
    runtime = LlamaCppRuntime(
        process_factory=factory, readiness_probe=probe, max_concurrency=1
    )
    spec = RuntimeSpec(key="chat", command=("llama-server", "--port", "0"))
    async with runtime.acquire(spec):
        # 名额被占：第二个等待者在超时窗口内拿不到 → 明确报错而不是无限等
        with pytest.raises(RuntimeError, match="等待模型推理空闲超时"):
            async with runtime.acquire(spec):
                pass  # pragma: no cover - 不可达
    await runtime.shutdown()


async def test_specs_have_independent_semaphores() -> None:
    """聊天与向量**各排各的队**（2C.8 / #37）：慢聊天不再顶住 embedding。"""
    async def factory(spec: RuntimeSpec) -> FakeProcess:
        return FakeProcess(spec)

    async def probe(process: FakeProcess, spec: RuntimeSpec) -> None:
        return None

    runtime = LlamaCppRuntime(
        process_factory=factory, readiness_probe=probe, max_concurrency=1
    )
    chat = RuntimeSpec(key="chat", command=("llama-server", "--port", "0"))
    embed = RuntimeSpec(key="embedding", command=("llama-server", "--port", "0"))
    async with runtime.acquire(chat):
        # 聊天名额占满，向量名额**不受影响**（拆分前共享一个名额会互相阻塞）
        embed_entered = False
        async with asyncio.timeout(0.5):
            async with runtime.acquire(embed):
                embed_entered = True
        assert embed_entered is True
    assert set(runtime._semaphores) == {"chat", "embedding"}
    await runtime.shutdown()
