"""进程共享的 HTTP 客户端生命周期。

模型与 embedding 适配器每次请求各自新建 `AsyncClient` 虽然没有泄漏，
但会丢掉连接复用。这里把客户端提升为应用生命周期资源；只有 `main.py`
的 lifespan 负责关闭，普通请求和测试用例不得各自关闭它。
"""

from __future__ import annotations

import httpx

_client: httpx.AsyncClient | None = None


def shared_http_client() -> httpx.AsyncClient:
    """返回进程内共享客户端；首次访问时惰性创建。"""

    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(
            timeout=None,
            limits=httpx.Limits(max_connections=50, max_keepalive_connections=20),
        )
    return _client


async def close_shared_http_client() -> None:
    """关闭共享客户端；重复调用是安全的。"""

    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None
