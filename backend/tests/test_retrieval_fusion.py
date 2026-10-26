"""混合检索融合算术的单测（阶段 3）。

这一层没有数据库，纯算术 —— 测的是"排序会不会被算错"，
不是"检索准不准"。准不准在 `knowledge_eval.py` 的对比里看。
"""

from __future__ import annotations

import pytest

from app.domain.retrieval_fusion import (
    RRF_K,
    has_lexical_signal,
    normalize_query,
    reciprocal_rank_fusion,
)

pytestmark = pytest.mark.unit


def test_normalize_strips_punctuation_and_collapses_spaces() -> None:
    assert normalize_query("采购金额超过十万，需要公开招标吗？") == "采购金额超过十万 需要公开招标吗"


def test_normalize_keeps_ascii_identifiers() -> None:
    # 编号是词面通道最该抓住的东西，不能被当成标点删掉
    assert normalize_query("PR-2026-0001 现在什么状态？") == "PR 2026 0001 现在什么状态"


def test_has_lexical_signal_rejects_punctuation_only() -> None:
    assert has_lexical_signal("？？") is False
    assert has_lexical_signal("？ ！ …") is False
    assert has_lexical_signal("多少钱") is True


def test_rrf_single_ranking_keeps_order() -> None:
    fused = reciprocal_rank_fusion([["a", "b", "c"]])
    assert [key for key, _score in fused] == ["a", "b", "c"]


def test_rrf_rewards_items_found_by_both_channels() -> None:
    # `b` 被两路都召回（稠密第 2、词面第 1），应当压过只被稠密排第 1 的 `a`
    fused = reciprocal_rank_fusion([["a", "b"], ["b", "c"]])
    assert fused[0][0] == "b"
    assert fused[0][1] == pytest.approx(1 / (RRF_K + 2) + 1 / (RRF_K + 1))


def test_rrf_is_deterministic_on_ties() -> None:
    # 同样的输入必须给出同样的顺序：否则评测数字会随机抖动
    first = reciprocal_rank_fusion([["a"], ["b"]])
    second = reciprocal_rank_fusion([["a"], ["b"]])
    assert first == second
    assert [key for key, _score in first] == ["a", "b"]  # 平手按 id 排


def test_rrf_rejects_bad_k() -> None:
    with pytest.raises(ValueError):
        reciprocal_rank_fusion([["a"]], k=0)
