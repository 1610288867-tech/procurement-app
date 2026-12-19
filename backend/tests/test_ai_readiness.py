"""H-003：AI 依赖就绪探测的单元测试。

不碰真模型服务：用 `httpx.MockTransport` 造几种响应（200/401/超时/连不上），
再验证缓存与“公开接口不泄漏 URL/密钥”。最后一条用假探测器测 `/health/ai` 的形状。
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

import app.main as main_module
from app.config import Settings
from app.infrastructure.ai_readiness import AiReadinessProbe
from app.main import app

pytestmark = pytest.mark.unit


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "knowledge_llm_provider": "openai",
        "knowledge_llm_base_url": "http://model.local:11434/v1",
        "knowledge_llm_api_key": "secret-key-not-to-leak",
        "knowledge_llm_model": "qwen-test",
        "knowledge_embedding_provider": "local",
        "knowledge_embedding_model": "bge-test",
    }
    base.update(overrides)
    return Settings(_env_file=None, **base)  # type: ignore[arg-type]


def _models(*names: str) -> httpx.Response:
    return httpx.Response(200, json={"data": [{"id": name} for name in names]})


def _probe(handler, clock=lambda: 0.0) -> tuple[AiReadinessProbe, list[str]]:
    calls: list[str] = []

    def recording(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return handler(request)

    return AiReadinessProbe(transport=httpx.MockTransport(recording), clock=clock), calls


async def test_ok_when_model_is_present_and_no_secrets_leak() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "model.local"
        assert request.url.path == "/v1/models"
        return _models("qwen-test")

    probe, calls = _probe(handler)
    payload = await probe.snapshot(_settings())

    assert payload["status"] == "ok"
    assert payload["cached"] is False
    assert payload["llm"]["model_present"] is True
    assert payload["llm"]["configured"] is True
    assert payload["llm"]["mode"] == "remote"
    assert payload["embedding"]["provider"] == "local"
    assert payload["embedding"]["detail"] == "local"
    assert len(calls) == 1

    # 公开接口：不能出现密钥，也不能出现内网地址。
    serialized = str(payload).lower()
    for forbidden in ("secret-key", "model.local", "http://"):
        assert forbidden not in serialized


async def test_unreachable_is_degraded() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    probe, _ = _probe(handler)
    payload = await probe.snapshot(_settings())

    assert payload["status"] == "degraded"
    assert payload["llm"]["reachable"] is False
    assert payload["llm"]["detail"] == "unreachable"


async def test_timeout_is_degraded_with_its_own_detail() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow", request=request)

    probe, _ = _probe(handler)
    payload = await probe.snapshot(_settings())

    assert payload["status"] == "degraded"
    assert payload["llm"]["detail"] == "timeout"


async def test_401_means_reachable_but_model_presence_unknown() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "auth"})

    probe, _ = _probe(handler)
    payload = await probe.snapshot(_settings())

    # 能收到 HTTP 响应就说明“去得了”；不能因为没带密钥就判不可达。
    assert payload["status"] == "ok"
    assert payload["llm"]["reachable"] is True
    assert payload["llm"]["model_present"] is None
    assert payload["llm"]["detail"] == "auth_required"


async def test_missing_model_is_degraded() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _models("some-other-model")

    probe, _ = _probe(handler)
    payload = await probe.snapshot(_settings())

    assert payload["status"] == "degraded"
    assert payload["llm"]["model_present"] is False
    assert payload["llm"]["detail"] == "model_missing"


async def test_cache_avoids_repeated_probes_until_ttl_expires() -> None:
    now = [0.0]

    def handler(request: httpx.Request) -> httpx.Response:
        return _models("qwen-test")

    probe, calls = _probe(handler, clock=lambda: now[0])

    first = await probe.snapshot(_settings())
    assert first["cached"] is False
    assert len(calls) == 1

    now[0] = 10.0
    second = await probe.snapshot(_settings())
    assert second["cached"] is True
    assert len(calls) == 1, "TTL 内不应再探测"

    now[0] = 31.0
    third = await probe.snapshot(_settings())
    assert third["cached"] is False
    assert len(calls) == 2, "TTL 过期后应重新探测一次"


async def test_local_embedding_is_not_probed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "model.local"
        return _models("qwen-test")

    probe, calls = _probe(handler)
    payload = await probe.snapshot(
        _settings(knowledge_embedding_provider="local")
    )

    assert payload["status"] == "ok"
    assert payload["embedding"]["detail"] == "local"
    assert payload["embedding"]["reachable"] is True
    assert len(calls) == 1, "本地哈希不该发外部请求"


async def test_invalid_embedding_provider_is_degraded() -> None:
    probe, _ = _probe(lambda request: _models("qwen-test"))
    payload = await probe.snapshot(
        _settings(knowledge_embedding_provider="bogus")
    )

    assert payload["status"] == "degraded"
    assert payload["embedding"]["detail"] == "invalid_provider"


async def test_llamacpp_assets_are_checked_without_inference(tmp_path: Path) -> None:
    executable = tmp_path / "llama-server.exe"
    executable.write_bytes(b"runtime")
    models = tmp_path / "models"
    models.mkdir()
    manifest = {
        "model_name": "test-chat",
        "url": "https://models.example.test/test-chat.gguf",
        "file_name": "test-chat.gguf",
        "expected_bytes": 8,
        "sha256": "0" * 64,
        "template": "test",
        "context_length": 512,
        "license": "MIT",
        "runtime_version": "llama.cpp test",
    }
    chat_manifest = tmp_path / "chat.json"
    embedding_manifest = tmp_path / "embedding.json"
    chat_manifest.write_text(json.dumps({**manifest, "embedding": False, "dimension": None}), encoding="utf-8")
    embedding_manifest.write_text(
        json.dumps({**manifest, "embedding": True, "dimension": 512}),
        encoding="utf-8",
    )
    chat_weight = models / "test-chat.gguf"
    embedding_weight = models / "embedding.gguf"
    chat_weight.write_bytes(b"12345678")
    embedding_weight.write_bytes(b"12345678")
    embedding_data = {**manifest, "file_name": "embedding.gguf"}
    embedding_manifest.write_text(json.dumps(embedding_data), encoding="utf-8")
    settings = _settings(
        knowledge_llm_provider="llamacpp",
        knowledge_embedding_provider="llamacpp",
        llamacpp_runtime_exe=str(executable),
        llamacpp_models_dir=str(models),
        llamacpp_chat_manifest=str(chat_manifest),
        llamacpp_embedding_manifest=str(embedding_manifest),
    )

    probe, calls = _probe(lambda request: (_ for _ in ()).throw(AssertionError("no HTTP")))
    payload = await probe.snapshot(settings)

    assert payload["status"] == "ok"
    assert payload["llm"]["mode"] == "local"
    assert payload["llm"]["model_present"] is True
    assert payload["embedding"]["provider"] == "llamacpp"
    assert payload["embedding"]["model_present"] is True
    assert calls == []


async def test_unconfigured_llm_is_a_valid_local_mode_not_degraded() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("未配置模型时不应探测任何地址")

    probe, _ = _probe(handler)
    payload = await probe.snapshot(
        _settings(
            knowledge_llm_base_url="",
            knowledge_llm_api_key="",
            knowledge_llm_model="",
            knowledge_embedding_provider="local",
        )
    )

    assert payload["status"] == "ok"
    assert payload["llm"]["configured"] is False
    assert payload["llm"]["mode"] == "local"
    assert payload["llm"]["detail"] == "not_configured"


async def test_invalid_base_url_is_reported_not_raised() -> None:
    probe, _ = _probe(lambda request: _models("qwen-test"))
    payload = await probe.snapshot(_settings(knowledge_llm_base_url="not-a-url"))

    assert payload["status"] == "degraded"
    assert payload["llm"]["detail"] == "invalid_url"


async def test_health_ai_endpoint_returns_probe_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeProbe:
        async def snapshot(self, settings: Settings) -> dict[str, object]:
            return {
                "status": "ok",
                "checked_at": "2026-11-12T00:00:00+00:00",
                "cached": False,
                "llm": {
                    "configured": True,
                    "mode": "remote",
                    "model": "fake-model",
                    "reachable": True,
                    "model_present": True,
                    "detail": "ok",
                    "latency_ms": 3,
                },
                "embedding": {
                    "configured": True,
                    "provider": "local",
                    "model": None,
                    "reachable": True,
                    "model_present": True,
                    "detail": "local",
                    "latency_ms": None,
                },
            }

    monkeypatch.setattr(main_module, "_ai_probe", FakeProbe())

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/health/ai")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["llm"]["model"] == "fake-model"
