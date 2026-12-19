"""embedding 相关纯函数/纯内存测试（M11 增强）。

这一层要钉住三件事：
**① 维度注册表**：没登记的模型要**报错**，而不是让它去撞数据库；
**② 本地哈希实现满足协议**（异步、返回维度正确）；
**③ 本地哈希与真模型的 `name` 必须不同** —— 名字一样就等于宣布"两个向量空间可比"，
而它们不可比：检索会静默变差。

**全程不打真网络**：llama.cpp 真模型协议由 `test_llamacpp_runtime.py` 用假运行时钉住。
"""

from __future__ import annotations

import pytest

from app.domain.embedding import (
    LOCAL_MODEL_NAME,
    MODEL_DIMENSIONS,
    VECTOR_DIM,
    resolve_dim,
)
from app.infrastructure.embeddings import (
    EmbeddingError,
    LocalHashEmbedding,
    OpenAiCompatibleEmbedding,
)

pytestmark = pytest.mark.unit


# ================================================================ 维度注册表


def test_local_model_is_registered_and_matches_the_column_dim() -> None:
    """本地哈希模型的维度**必须等于 `VECTOR_DIM`**（列定义用的是它）。

    这两个数一旦不一致，插入就会在数据库层报错 ——
    这条断言把"应用层常量与注册表"绑在一起。
    """
    assert MODEL_DIMENSIONS[LOCAL_MODEL_NAME] == VECTOR_DIM


def test_unregistered_model_is_rejected_with_a_helpful_message() -> None:
    """**没登记的模型要报错**，而且报错信息要告诉人去哪加。

    不报错的话错误会推迟到数据库层，而那里的报错不会说"是哪个模型给的什么维度"，
    排查要多绕好几步。
    """
    with pytest.raises(ValueError) as excinfo:
        resolve_dim("someone/unknown-model")
    message = str(excinfo.value)
    assert "MODEL_DIMENSIONS" in message, "要指出改哪里"
    assert "local-hash" in message, "要列出已登记的有哪些"


def test_registered_real_models_have_expected_dimensions() -> None:
    """真模型的维度**是模型定的**，这里钉住我们登记的值。

    钉它的理由：改错这个数（例如把 bge-m3 写成 512）不会立刻报错，
    而是在插入时才发现 —— 而那时你可能已经改了迁移。
    """
    assert resolve_dim("quentinz/bge-small-zh-v1.5") == 512
    assert resolve_dim("bge-m3") == 1024


# ================================================================ 本地哈希实现


async def test_local_hash_satisfies_the_protocol() -> None:
    """哈希实现也要满足协议（异步），这样"换实现不改调用方"。"""
    embedder = LocalHashEmbedding()
    assert embedder.name == LOCAL_MODEL_NAME
    assert embedder.dim == VECTOR_DIM
    vectors = await embedder.embed(["采购管理办法", "差旅费报销标准"])
    assert len(vectors) == 2
    assert all(len(vector) == VECTOR_DIM for vector in vectors)


async def test_local_hash_name_differs_from_real_models() -> None:
    """**哈希的名字不能与真模型相同。**

    名字是检索时的过滤条件（`knowledge_docs.embedding_model`）。
    同名就意味着"两个不可比的向量空间被当成同一个"，
    检索结果会静默变差 —— 这种 bug 没有任何报错可以依赖。
    """
    hash_name = LocalHashEmbedding().name
    assert hash_name not in {"quentinz/bge-small-zh-v1.5", "bge-m3", "nomic-embed-text"}


class _FakeEmbeddingResponse:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


class _FakeEmbeddingClient:
    def __init__(self, payloads: list[dict]) -> None:
        self._payloads = payloads
        self.calls: list[dict] = []

    async def post(self, url: str, json: dict, headers: dict | None = None, timeout: float | None = None):
        self.calls.append({"url": url, "json": json, "headers": headers or {}})
        return _FakeEmbeddingResponse(self._payloads[len(self.calls) - 1])


async def test_openai_compatible_embedding_orders_batches_and_sends_auth(monkeypatch) -> None:
    import app.infrastructure.embeddings as module

    client = _FakeEmbeddingClient(
        [
            {
                "data": [
                    {"index": 1, "embedding": [0.2] * 512},
                    {"index": 0, "embedding": [0.1] * 512},
                ]
            }
        ]
    )
    monkeypatch.setattr(module, "shared_http_client", lambda: client)
    embedder = OpenAiCompatibleEmbedding(
        base_url="http://model.local:8082/v1/",
        api_key="k",
        model="quentinz/bge-small-zh-v1.5",
    )
    vectors = await embedder.embed(["甲", "乙"])
    assert len(vectors) == 2
    assert vectors[0][0] == 0.1 and vectors[1][0] == 0.2
    assert client.calls[0]["url"] == "http://model.local:8082/v1/embeddings"
    assert client.calls[0]["headers"]["Authorization"] == "Bearer k"
    assert await embedder.embed([]) == []


async def test_openai_compatible_embedding_rejects_wrong_dimension(monkeypatch) -> None:
    import app.infrastructure.embeddings as module

    client = _FakeEmbeddingClient([{"data": [{"index": 0, "embedding": [0.1] * 10}]}])
    monkeypatch.setattr(module, "shared_http_client", lambda: client)
    embedder = OpenAiCompatibleEmbedding(
        base_url="http://model.local:8082/v1",
        api_key=None,
        model="quentinz/bge-small-zh-v1.5",
    )
    with pytest.raises(EmbeddingError, match="512"):
        await embedder.embed(["甲"])
