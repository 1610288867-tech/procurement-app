"""问答 token 配额的共享闸门：HTTP 边界与 Agent 任务 Worker 走同一份口径。

============================ 为什么单独一个模块 ============================
配额是**接入层**的关注点（协调者不该知道自己被谁调用，也不该依赖
"当前时间"这种外部状态 —— 见 `_charge_quota_stream` 原有的位置选择说明），
但"接入层"不止 HTTP 一个：Agent 任务 Worker 也会用真实身份发起问答。
两条路径各写一遍，改一边忘一边，"Worker 绕过配额"这种洞就是这么来的。
所以闸门的**实现**收在这里，由每个接入点在进入协调者之前、返回之后调用。

三件事：

    ensure_chat_quota            提问前检查；拒绝抛 ChatQuotaExceededError（HTTP 429）
    charge_chat_quota            回答后记账：真实用量优先，拿不到按估算上界
    estimate_tokens_for_quota    估算口径（只用于配额，绝不写进 chat_messages）
"""

from __future__ import annotations

from typing import Any

from app.errors import ChatQuotaExceededError
from app.infrastructure.token_quota import TokenQuota, estimate_tokens


def _source_content(source: Any) -> str:
    """从一条来源里取正文。**两种形状都要认**。

    ============================ 这里踩过一个"不报错只算错"的坑 ============================
    第一版写的是 `getattr(source, "content", "")` —— 那假设来源是 `Source` 对象。
    但 HTTP 路径拿到的 `body["sources"]` 是**已经序列化过的字典**：

        `getattr({"content": "..."}, "content", "")` → `""`   ← 不报错，静默取空

    后果：**每条来源都算成 0 token**，配额只按"问题 + 回答"记账。
    而上下文的主体恰恰是来源（5 条 × 600 字 ≈ 3000 token）——
    于是配额上限形同虚设，一条正常提问只被记十几个 token。

    这就是 AGENTS 里那类"不会报错、只会算错"的地方，只能靠**实际取值对账**发现
    （我对着 `手工估算 vs 已记` 两个数才看出来）。
    """
    if isinstance(source, dict):
        return str(source.get("content") or "")
    return str(getattr(source, "content", ""))


def estimate_tokens_for_quota(*, question: str, sources: list[Any], answer: str) -> int:
    """这次问答大概吃掉多少 token（**配额记账用，不是真实用量**）。

    ============================ 为什么要算上来源 ============================
    上下文的主体是**检索到的制度片段**（检索 5 条 × 600 字 ≈ 3000 token），
    而不是用户那十几个字的问题。只按问题估算的话配额形同虚设 ——
    一次提问实际吃掉几千 token，账上只记十几，上限 20 万会被刷成几万次。

    ⚠️ 这个数**只用于配额判断**：`chat_messages.prompt_tokens` 里存的必须是
    模型返回的真实用量（拿不到就留 `NULL`），两者绝不能混
    （见 `domain/cost.py` 的口径说明）。
    """
    return estimate_tokens(question + answer) + sum(
        estimate_tokens(_source_content(source)) for source in sources
    )


async def ensure_chat_quota(quota: TokenQuota, user_id: str, *, now: float) -> None:
    """提问前的配额检查；拒绝时抛 `ChatQuotaExceededError`（HTTP 429）。

    返回原因字符串而不是布尔值的口径见 `infrastructure/token_quota.py` 的
    `check`：这里是"用超了"与"问得太快"两个不同的拒绝原因，由异常消息带到前端。
    """
    reason = await quota.check(user_id, now=now)
    if reason is not None:
        raise ChatQuotaExceededError(reason)


async def charge_chat_quota(
    quota: TokenQuota,
    user_id: str,
    body: dict[str, Any],
    *,
    question: str,
    now: float,
) -> None:
    """按这次问答记一笔 token 用量。

    ============================ 拿不到真实用量时**必须**按估算记账 ============================
    流式接口可能不返回 `usage`。此时若记 0，"上游不返回 usage"就成了一条
    **绕过配额的免费通道** —— 而那恰恰是最该被限制的路径（用量无法核对）。
    所以这里：**有真实用量就用真实的，没有就用估算上界**。
    """
    prompt_tokens = body.get("prompt_tokens")
    completion_tokens = body.get("completion_tokens")
    if prompt_tokens is not None and completion_tokens is not None:
        charged = int(prompt_tokens) + int(completion_tokens)
    else:
        charged = estimate_tokens_for_quota(
            question=question,
            sources=body.get("sources") or [],
            answer=str(body.get("answer") or ""),
        )
    await quota.record(user_id, tokens=charged, now=now)
