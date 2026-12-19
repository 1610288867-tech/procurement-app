"""混合检索的**融合算术**（阶段 3）。

为什么这一步先写纯函数：融合会**静默改错排序**。
权重写错、忘了归一化、把 `None` 当成 0 —— 都不会报错，
只会让"该排第一的那一片"掉到第三，然后引用错位。
所以先有可测的算术，再让用例层用它。

两条通道：
- **稠密**：余弦相似度（`bge-small-zh` 的语义匹配，口语化问法靠它）；
- **词面**：`pg_trgm` 的 trigram 相似度（编号、专名、条款号靠它 ——
  这些恰好是向量模型最容易"看漏"的东西）。

**为什么用 RRF（倒数排名融合）而不是加权和**：
两个分数**量纲不同**，中文短问句的 trigram 相似度普遍只有 0.05–0.3，
而余弦动辄 0.6 以上；直接加权等于"词面通道永远不起作用"。
实测过一次：加权和（0.7/0.3）跑 47 条评测，指标与纯稠密**一模一样**——
不是融合写错了，是词面那一票被量纲淹掉了。
RRF 只看**名次**，两路各自排完名次再相加，与量纲无关，这是它在这里的理由。

注意：RRF 分**只用于排序**，不参与 `min_score` 阈值 —— 阈值是在余弦上标定的
（见 `KnowledgeCoordinator._to_source`）。
"""

from __future__ import annotations

import re
from collections.abc import Sequence

#: RRF 的平滑常数（原论文取 60）。越大则"名次差距"的影响越平缓。
RRF_K = 60

#: 两路各取 `top_k × 这个倍数` 当候选池。显式写出来，
#: 是为了让"候选池多大"变成可讨论的参数，而不是散在调用处的 `top_k * 4`。
CANDIDATE_MULTIPLIER = 4

#: 归一化后短于这个长度就不走向量+词面混合（单字问句 trigram 全是噪声）。
MIN_QUERY_CHARS = 2

#: 两路的权重：`(稠密, 词面)`。
#:
#: **这是实测选的，不是拍的**：等权（1.0/1.0）跑 47 条评测，MRR 从 0.943 掉到
#: 0.787 —— 中文短问句的 trigram 名次接近随机，等权相加会把稠密正确的第 1 名
#: 压到第 2 名。词面通道只该在"编号/专名真的对得上"时起作用，所以给它一个小权重；
#: 具体取值与 0.1 / 0.2 / 0.35 的对比见 `docs/AI-评测baseline.md` 阶段 3。
RRF_WEIGHTS: tuple[float, float] = (1.0, 0.2)

#: 标点与空白：`similarity()` 把标点也算进 trigram，会把分数压低。
#: 中文问句里最常见的干扰就是问号与逗号。
_PUNCTUATION = re.compile(r"[^\w\u4e00-\u9fff]+")
_SPACES = re.compile(r"\s+")


def normalize_query(text: str) -> str:
    """去掉标点、压缩空白 —— 只给 `similarity()` 用，不改用户看到的问题。

    不做的两件事（都是刻意的）：
    - **不做分词**：没有引入分词器，中文按字符切 trigram 已经够用；
    - **不删疑问词**："多少""是否"这些词本身带语义，删掉反而让
      口语化问句与制度原文的距离变大。
    """
    return _SPACES.sub(" ", _PUNCTUATION.sub(" ", text)).strip()


def has_lexical_signal(text: str) -> bool:
    """归一化后还剩得下东西吗 —— 只剩标点的问题不走向量+词面混合。"""
    return len(normalize_query(text)) >= MIN_QUERY_CHARS


_WORD_CHARS = re.compile(r"[0-9a-z\u4e00-\u9fff]+")


def char_bigrams(text: str) -> set[str]:
    """提取汉字/字母数字的连续二元组，供不依赖数据库 locale 的词面覆盖度使用。"""
    normalized = normalize_query(text).lower()
    grams: set[str] = set()
    for token in _WORD_CHARS.findall(normalized):
        if len(token) == 1:
            grams.add(token)
        for index in range(len(token) - 1):
            grams.add(token[index : index + 2])
    return grams


def lexical_coverage(query: str, content: str) -> float:
    """查询二元组在候选正文中的覆盖率（0–1）。

    部分 PostgreSQL 的 pg_trgm 对中文返回空 trigram，SQL 词面通道会静默失效；
    这里用应用层二元组覆盖补充中文精确术语信号，不改变余弦阈值语义。
    """
    query_grams = char_bigrams(query)
    if not query_grams:
        return 0.0
    content_grams = char_bigrams(content)
    if not content_grams:
        return 0.0
    return len(query_grams & content_grams) / len(query_grams)


def reciprocal_rank_fusion(
    rankings: Sequence[Sequence[str]],
    *,
    k: int = RRF_K,
    weights: Sequence[float] | None = None,
) -> list[tuple[str, float]]:
    """多路名次表 → 融合分（降序）。

    `rankings` 每一路是"按相关性从高到低的 id 列表"（只传名次，不传分数）。
    同一 id 出现在多路时**分数相加**：被两路同时召回的片，排名应当更靠前。

    `weights` 给每一路一个权重（默认等权）。**为什么需要它**：词面通道在
    中文短问句上信息量低（trigram 相似度普遍 0.05–0.3，名次接近随机），
    等权相加会把稠密的第 1 名拉到第 2 名 —— 实测 MRR 0.943 → 0.787。
    权重的取值是**实测选的**，不是拍的，见 `docs/AI-评测baseline.md` 阶段 3。

    平手时按 id 排序，**保证结果确定** —— 否则同样的输入两次跑出不同顺序，
    评测数字会随机抖动，而这种抖动最容易被误读成"模型不稳定"。
    """
    if k <= 0:
        raise ValueError(f"RRF 常数应为正数：{k}")
    if weights is not None and len(weights) != len(rankings):
        raise ValueError(f"权重路数 {len(weights)} 与名次表 {len(rankings)} 不一致")
    per_ranking = list(weights) if weights is not None else [1.0] * len(rankings)
    scores: dict[str, float] = {}
    for weight, ranking in zip(per_ranking, rankings, strict=True):
        for rank, key in enumerate(ranking, start=1):
            scores[key] = scores.get(key, 0.0) + weight / (k + rank)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))
