"""检索重排 v1（阶段 7.2）—— **只改顺序，不改"要不要回答"**。

============================ 为什么先做规则重排 ============================
混合检索（阶段 3）已经让 `Recall@5 = 1.000`，瓶颈是**排序**而不是"找不找得到"。
但在现有 47 条评测上，正确片段几乎都在第 1 名 —— 接一个重排模型也测不出差异。
阶段 7.1 先补了 `identifier` 分桶：问句带标题/条款号，而正文不含标题，
这时**稠密检索看不到标题**，排序会掉到第 2 名甚至另一个部门的同名制度。

v1 只做"规则重排"，不引模型：特征是确定的、可解释的、零新依赖。
它回答的问题很窄：**候选池里已经有正确片段时，把它往前挪。**

============================ 一条硬边界：只重排，不增删 ============================
输出必须是输入的一个排列，且**同输入同输出**（确定性）。
特征缺失、问句里没有任何标识、候选里没有标题命中时，原样保留 RRF 顺序。
这样"重排坏了"最坏也只是回到阶段 3 的行为，不会把候选弄丢。

============================ 分数不是阈值 ============================
这里的 `score` **只用于排序**。`min_score` / `strong_score` 是在余弦上标定的，
`decide_grounding` / `has_confident_grounding` 又都取 `max(source.score)` ——
顺序变化不会改变"答不答、走不走 Agent"。这条必须保持，否则重排会静默改掉拒答语义。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.domain.retrieval_fusion import lexical_coverage

#: 标题命中的权重。为什么最高：问句里出现某份制度的标题，是最强的"这一条属于它"的信号，
#: 而稠密检索**看不到标题**（标题不在 `knowledge_chunks.content` 里）。
#:
#: 取 0.7 的判据：线性名次分在 3 条候选时是 1.0 / 0.667 / 0.333 ——
#: 要搬动"第 3 名 + 标题命中"越过第 1 名，权重必须 > 0.667。
#: 候选池（20 条）里名次间隔只有 0.05，0.7 能搬动 14 个身位，但不会无限放大。
TITLE_WEIGHT = 0.7

#: 条款号匹配的权重。它只能说明"这一条在正文里"，不能说明是哪份制度
#: （几乎每份制度都有"第三条"），所以权重低于标题。
CLAUSE_WEIGHT = 0.3

#: 精确数量匹配（金额/期限）的权重。数字是最硬的证据，但同值也可能跨制度出现。
QUANTITY_WEIGHT = 0.2

#: 应用层中文二元组覆盖率权重。部分 PostgreSQL 的 pg_trgm 对中文返回空 trigram，
#: SQL 词面通道会静默失效；覆盖度是确定性排序特征，不参与「是否回答」的阈值。
LEXICAL_WEIGHT = 0.8

#: 标题的常见后缀。去掉它之后剩下的"核心名"才拿来和问句比对：
#: "服务类采购管理细则" → "服务类采购"，问句"服务类采购十万元…"才能命中。
_TITLE_SUFFIX = re.compile(r"(?:管理细则|管理办法|实施细则|办法|细则|规定|制度)$")
#: 标题里的括号补充（"专项支出管理办法（华东区）"）——完整标题仍然优先匹配。
_TITLE_PAREN = re.compile(r"[（(].*?[）)]")

#: 只认"第X条"这一种条款号；不解析"第X章第Y节"（当前语料没有，先不做）。
_CLAUSE = re.compile(r"第[一二三四五六七八九十百千零〇两0-9]+条")

#: 数量 + 单位。中文数字必须**从开头贪婪吃**，否则"八万元"会在"十八万元"里被误命中。
_QUANTITY = re.compile(
    r"[一二三四五六七八九十百千万亿零〇两0-9]+"
    r"(?:万元|元|个工作日|工作日|年|%|％)"
)


@dataclass(frozen=True)
class RerankCandidate:
    """一条候选（重排只依赖这些字段，不碰数据库）。"""

    chunk_id: str
    content: str
    doc_title: str
    chunk_no: int
    #: 稠密余弦；不参与加权（阈值仍只吃它），放在这里是为了排障时能看见原分。
    cosine: float
    #: 融合后的原始名次（1 起）。
    rank: int


@dataclass(frozen=True)
class RerankFeatures:
    """一条候选的特征值（0–1）。暴露出来是为了让单测能直接断言特征，而不是只看顺序。"""

    title: float
    clause: float
    quantity: float
    lexical: float = 0.0


def extract_clauses(text: str) -> list[str]:
    """问句里的条款号（去重、保持出现顺序）。"""
    return list(dict.fromkeys(_CLAUSE.findall(text)))


def extract_quantities(text: str) -> list[str]:
    """问句里的"数字 + 单位"。

    用 token 集合比对而不是子串包含：`八万元` 是 `十八万元` 的子串，
    直接 `in` 会让华东区的"八万元"错误命中华南区的"十八万元"。
    """
    return list(dict.fromkeys(_QUANTITY.findall(text)))


def title_core(title: str) -> str:
    """标题去掉后缀与括号补充后的核心名；短于 4 字返回空串。

    短核心（例如"采购"）太泛，命中它不代表问的是这份制度 —— 宁可不用。
    """
    base = _TITLE_PAREN.sub("", title).strip()
    core = _TITLE_SUFFIX.sub("", base).strip()
    return core if len(core) >= 4 else ""


def features_for(query: str, candidate: RerankCandidate) -> RerankFeatures:
    """这条候选对问句的特征。全部是确定性的字符串比对。"""
    # 完整标题 1.0，核心名 0.5：核心名可能同时命中同名的两篇（如"专项支出"），
    # 完整标题（带"华东区"）才是唯一标识。
    title = 0.0
    if candidate.doc_title:
        if candidate.doc_title in query:
            title = 1.0
        elif (core := title_core(candidate.doc_title)) and core in query:
            # 核心名只给 0.2：两篇同核心、不同地区的制度都会命中它
            # （"专项支出"同时属于华东/华南），给高了会互相抵消掉完整标题的优势。
            # 0.2 仍足够让"服务类采购十万元…"这种省掉"管理细则"的问句受益。
            title = 0.2

    clauses = extract_clauses(query)
    clause = (
        sum(1 for item in clauses if item in candidate.content) / len(clauses)
        if clauses
        else 0.0
    )

    quantities = extract_quantities(query)
    if quantities:
        content_quantities = set(extract_quantities(candidate.content))
        quantity = sum(1 for item in quantities if item in content_quantities) / len(
            quantities
        )
    else:
        quantity = 0.0
    lexical = lexical_coverage(query, candidate.content)
    return RerankFeatures(
        title=title, clause=clause, quantity=quantity, lexical=lexical
    )


def rerank(
    query: str, candidates: Sequence[RerankCandidate]
) -> list[RerankCandidate]:
    """按"RRF 名次 + 可解释特征"重排，返回**输入的一个排列**。

    基础分用**线性名次分**（`(N-rank+1)/N`），而不是 `1/rank`：
    线性分让"第 3 名 + 标题命中"能越过第 1 名，而 `1/rank` 的 0.333/1.0 差距
    需要很大的权重才搬得动。权重是常量，不做"按语料自适应" ——
    那会在小样本上过拟合，而且解释不了。
    """
    items = list(candidates)
    if len(items) <= 1:
        return items
    total = len(items)
    scored: list[tuple[float, int, str, RerankCandidate]] = []
    for candidate in items:
        features = features_for(query, candidate)
        base = (total - candidate.rank + 1) / total
        # ⚠️ **数字只有在标题/条款已经建立关系时才加分。**
        # 反例（实测 C-08）：问"服务类采购十万元可以用什么方式"，
        # 正确答案写的是区间"五万至三十万"，而干扰制度里恰好有"十万元" ——
        # 单独给数字加分会把干扰项顶到第 1 名。数字是证据，但**不是独立的证据**。
        quantity = features.quantity if (features.title or features.clause) else 0.0
        score = (
            base
            + TITLE_WEIGHT * features.title
            + CLAUSE_WEIGHT * features.clause
            + QUANTITY_WEIGHT * quantity
            + LEXICAL_WEIGHT * features.lexical
        )
        # 平手时回到原始名次（再平手用 chunk_id）—— 保证输出稳定、可复现。
        scored.append((score, candidate.rank, candidate.chunk_id, candidate))
    scored.sort(key=lambda item: (-item[0], item[1], item[2]))
    return [item[3] for item in scored]
