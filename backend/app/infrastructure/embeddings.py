"""离线哈希 embedding 与统一错误类型。

真模型 embedding 由 `llamacpp_runtime.SettingsLlamaCppEmbedding` 提供；
`LocalHashEmbedding` 是显式选择的离线退路。两者都实现 `EmbeddingPort`。

============================ 为什么这里要写"不做静默降级" ============================
任何"模型不可用就退回哈希"的写法都是**错的**，两个理由：

    ① 向量空间会**被污染**。哈希与真模型的向量落进同一列，
       而余弦距离在它们之间没有意义 —— 检索结果会静默变差，
       表现是"有时候答得对、有时候答得离谱"，极难定位。
    ② 检索是按 `knowledge_docs.embedding_model` **过滤**的
       （见 `knowledge_repo.current_doc_ids`），所以"退回哈希"之后
       真模型建的文档会**一条都检索不到**，而不是"检索得差一点"。

所以模型不可用时**抛错**，由协调者翻成明确的失败（503 + 原因）。
**明确的失败比静默的劣化好。**
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

import httpx

from app.domain.embedding import LOCAL_MODEL_NAME, VECTOR_DIM, embed_text, resolve_dim
from app.infrastructure.http_client import shared_http_client

logger = logging.getLogger("procurement.embeddings")


class EmbeddingError(RuntimeError):
    """embedding 模型调用失败。**刻意与"检索不到"区分开**。

    调用方据此给出 503 而不是"查不到相关规定"——
    后者会让用户以为知识库里没有这条制度，而事实是**服务坏了**。
    """


class LocalHashEmbedding:
    """把 `domain/embedding.embed_text` 包成 `EmbeddingPort`。

    ============================ 它存在，但**不该被静默使用** ============================
    哈希实现是纯函数、离线可用，所以它是"没装模型时也能把链路跑通"的退路。
    但要注意两件事：

      ① **它没有语义能力**（见 `domain/embedding.py` 文件头）：靠字面重合，
         "多少钱要招标"与"采购金额超过十万元须公开招标"几乎检索不到；
      ② 它的向量与真模型的向量**不可比**，混用会让检索静默变差。

    所以它由**配置显式选择**，而不是在"模型调用失败"时自动顶上 ——
    真模型失败时必须响亮地报错。
    """

    def __init__(self) -> None:
        self.name = LOCAL_MODEL_NAME
        self.dim = VECTOR_DIM

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        # 纯函数、瞬间返回；写成 async 只是为了满足协议（换实现不改调用方）
        return [embed_text(text) for text in texts]


class OpenAiCompatibleEmbedding:
    """外部 OpenAI 兼容 llama-model 服务的 `/embeddings`（容器或独立模型服务）。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None,
        model: str,
        timeout: float = 120.0,
        batch_size: int = 32,
    ) -> None:
        self._url = base_url.rstrip("/") + "/embeddings"
        self._api_key = api_key
        self._model = model
        self._timeout = timeout
        self._batch_size = batch_size
        self.name = model
        self.dim = resolve_dim(model)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        client = shared_http_client()
        vectors: list[list[float]] = []
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        for start in range(0, len(texts), self._batch_size):
            batch = list(texts[start : start + self._batch_size])
            try:
                response = await client.post(
                    self._url,
                    json={"model": self._model, "input": batch},
                    headers=headers,
                    timeout=self._timeout,
                )
                response.raise_for_status()
                payload = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                # 详情（URL、异常原文）只进日志：这个 message 会一路走到
                # 客户端的错误提示里，带内部地址就等于把内网拓扑发出去。
                logger.warning(
                    "embedding call failed model=%s url=%s error=%s",
                    self._model,
                    self._url,
                    exc,
                )
                raise EmbeddingError(
                    f"调用 embedding 模型失败（{self._model}）：{type(exc).__name__}"
                ) from exc
            data = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(data, list) or len(data) != len(batch):
                raise EmbeddingError(
                    f"embedding 模型返回的形状不对（{self._model}）：期望 {len(batch)} 条"
                )
            ordered: dict[int, list[float]] = {}
            for item in data:
                if not isinstance(item, dict) or not isinstance(item.get("index"), int):
                    raise EmbeddingError("embedding 返回项缺少 index")
                embedding = item.get("embedding")
                if not isinstance(embedding, list) or len(embedding) != self.dim:
                    got = len(embedding) if isinstance(embedding, list) else type(embedding).__name__
                    raise EmbeddingError(
                        f"embedding 维度不符（{self._model}）：期望 {self.dim}，实际 {got}"
                    )
                ordered[item["index"]] = embedding
            if set(ordered) != set(range(len(batch))):
                raise EmbeddingError("embedding 返回 index 不连续")
            vectors.extend(ordered[index] for index in range(len(batch)))
        return vectors
