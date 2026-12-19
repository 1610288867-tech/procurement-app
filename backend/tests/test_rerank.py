"""规则重排 v1 的纯函数测试（阶段 7.2）。

要钉住四件事：
1. **标题命中能搬动名次**（这是 identifier 分桶的靶子）；
2. **只重排、不增删**：输出是输入的排列，且确定性；
3. **无信号时原样保留 RRF 顺序**（重排坏了最坏回到阶段 3，不丢候选）；
4. **数量 token 不能被更长的数字误命中**（"八万元" vs "十八万元"）。

不碰数据库、不碰 HTTP；毫秒级。
"""

from __future__ import annotations

import pytest

from app.domain.rerank import (
    RerankCandidate,
    extract_quantities,
    features_for,
    rerank,
    title_core,
)
from app.domain.retrieval_fusion import lexical_coverage

pytestmark = pytest.mark.unit


def _candidate(
    chunk_id: str, *, title: str, content: str, rank: int, chunk_no: int = 0
) -> RerankCandidate:
    return RerankCandidate(
        chunk_id=chunk_id,
        content=content,
        doc_title=title,
        chunk_no=chunk_no,
        cosine=0.9,
        rank=rank,
    )


def test_title_match_promotes_the_right_document() -> None:
    """两篇正文逐字相同、只有标题不同：稠密分不开，标题重排必须搬得动。"""
    body = "第三条 每人每天场地费上限四百元，资料费上限一百元。"
    wrong = _candidate("b", title="专项支出管理办法（华南区）", content=body, rank=1)
    right = _candidate("a", title="专项支出管理办法（华东区）", content=body, rank=2)

    ordered = rerank("《专项支出管理办法（华东区）》第三条的场地费上限是多少？", [wrong, right])

    assert [item.chunk_id for item in ordered] == ["a", "b"]


def test_clause_and_quantity_features_are_explainable() -> None:
    candidate = _candidate(
        "a",
        title="采购管理办法",
        content="第三条 超过十万元的，应当公开招标。",
        rank=1,
    )
    features = features_for("《采购管理办法》第三条超过十万元怎么办？", candidate)
    assert features.title == 1.0
    assert features.clause == 1.0
    assert features.quantity == 1.0


def test_quantity_token_does_not_match_a_longer_number() -> None:
    """"八万元" 是 "十八万元" 的子串 —— 直接 `in` 会造出假命中。"""
    assert extract_quantities("超过十八万元的支出") == ["十八万元"]
    assert extract_quantities("超过八万元的支出") == ["八万元"]
    assert "八万元" not in extract_quantities("超过十八万元的支出")


def test_title_core_matches_a_shortened_document_name() -> None:
    """问句说"服务类采购"，标题是"服务类采购管理细则"：核心名 0.2 分。"""
    assert title_core("服务类采购管理细则") == "服务类采购"
    assert title_core("采购管理办法") == ""  # "采购" 太短，宁可不匹配
    candidate = _candidate(
        "a", title="服务类采购管理细则", content="五万元至三十万元可竞争性磋商。", rank=1
    )
    features = features_for("服务类采购十万元，可以采用什么方式？", candidate)
    assert features.title == 0.2


def test_quantity_alone_does_not_promote_a_distractor() -> None:
    """**实测 C-08**：干扰制度里恰好有"十万元"，但正确答案写的是区间。

    数字只有在标题/条款已经建立关系时才算证据；否则它会把干扰项顶上来。
    """
    right = _candidate(
        "a", title="服务类采购管理细则", content="五万元至三十万元可采用竞争性磋商。", rank=1
    )
    distractor = _candidate(
        "b", title="固定资产管理办法", content="单价十万元以上的报废报总经理批准。", rank=2
    )
    ordered = rerank("服务类采购十万元，可以采用什么方式？", [right, distractor])
    assert [item.chunk_id for item in ordered] == ["a", "b"]


def test_quantity_is_used_when_title_already_matches() -> None:
    candidate = _candidate(
        "a", title="专项支出管理办法（华东区）", content="超过八万元的支出须审批。", rank=1
    )
    features = features_for("《专项支出管理办法（华东区）》第五条超过八万元怎么办？", candidate)
    assert features.title == 1.0
    assert features.quantity == 1.0


def test_no_signal_keeps_the_fused_order() -> None:
    """问句里没有标题/条款号/数量时，重排不得自己造顺序。"""
    first = _candidate("a", title="甲办法", content="与问句无关的内容", rank=1)
    second = _candidate("b", title="乙办法", content="也与问句无关", rank=2)
    ordered = rerank("这个流程大概要多久", [first, second])
    assert [item.chunk_id for item in ordered] == ["a", "b"]


def test_rerank_is_a_stable_permutation() -> None:
    """输出集合必须与输入完全相同；同输入重复调用结果一致。"""
    items = [
        _candidate("a", title="甲办法", content="第三条 内容甲", rank=1),
        _candidate("b", title="乙办法", content="第三条 内容乙", rank=2),
        _candidate("c", title="丙办法", content="第三条 内容丙", rank=3),
    ]
    first = rerank("《乙办法》第三条怎么说？", items)
    second = rerank("《乙办法》第三条怎么说？", items)

    assert {item.chunk_id for item in first} == {item.chunk_id for item in items}
    assert [item.chunk_id for item in first] == [item.chunk_id for item in second]
    assert [item.chunk_id for item in first][0] == "b"


def test_low_rank_with_title_can_beat_rank_one() -> None:
    """权重必须足够搬动"第 3 名 + 标题命中"越过第 1 名，否则重排只是装饰。"""
    items = [
        _candidate("a", title="甲办法", content="第三条 相同的正文", rank=1),
        _candidate("b", title="乙办法", content="第三条 相同的正文", rank=2),
        _candidate("c", title="丙办法", content="第三条 相同的正文", rank=3),
    ]
    ordered = rerank("《丙办法》第三条怎么说？", items)
    assert ordered[0].chunk_id == "c"


def test_cjk_lexical_coverage_and_rerank_promotes_exact_term() -> None:
    assert lexical_coverage("紧急采购核验标记", "紧急采购核验标记是 XQ") > 0.8
    assert lexical_coverage("紧急采购核验标记", "完全无关内容") == 0.0
    generic = _candidate(
        "generic", title="采购管理办法", content="采购审批权限的一般规定", rank=1
    )
    exact = _candidate(
        "exact",
        title="长文档",
        content="第三十七条 紧急采购补办书面审批，核验标记是 XQ-LONG-TOKEN-2026。",
        rank=2,
    )
    filler_a = _candidate("f1", title="甲", content="无关一", rank=3)
    filler_b = _candidate("f2", title="乙", content="无关二", rank=4)
    ordered = rerank(
        "紧急采购补办书面审批的核验标记是什么",
        [generic, exact, filler_a, filler_b],
    )
    assert ordered[0].chunk_id == "exact"
