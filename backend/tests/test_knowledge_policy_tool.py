"""`search_policy` 工具里那两块**纯逻辑**的测试（M12+++ 查制度工具）。

============================ 为什么单独测这两块 ============================
`search_policy` 的整条链路（模型 → 工具 → 检索 → 编号 → 两层引用校验）要真模型
和真向量库才跑得起来，那是集成测试的事。但其中两块是**纯函数**，而且错了
**不会报错**：

    ① `_seeded_sources` —— 续跑时从轨迹里捞回已分配过的来源。
       它错 → 这次新查到的片段复用了上次的编号 → 模型写的 `[6]` 指到另一片原文，
       而引用校验只检查"6 存在" → **通过**。
    ② `_source_from_payload` —— 把 JSONB 里的载荷还原成领域对象。
       它错 → 引用卡片点开是空的。

两者的共同点是"输出看起来正常"，所以必须离线钉住。
"""

from __future__ import annotations

import pytest

from app.application.coordinators.knowledge import KnowledgeCoordinator, _seeded_sources
from app.domain.grounded_answer import Source

pytestmark = pytest.mark.unit


def _source(number: int, chunk_id: str) -> Source:
    return Source(
        number=number,
        doc_id="doc-1",
        doc_title="紧急采购管理办法",
        doc_version=2,
        chunk_no=3,
        content="紧急采购需在五个工作日内提交事后说明。",
        score=0.8123,
        chunk_id=chunk_id,
    )


# ---------------------------------------------------------------- ① 续跑时的来源


def _trace_with_sources(rows: list[dict]) -> list[dict]:
    return [
        {"round": 1, "kind": "tool_call", "detail": "调用 search_policy", "tool": "search_policy"},
        {"round": 1, "kind": "tool_result", "detail": "查制度 2 片", "sources": rows},
    ]


def test_seeded_sources_keeps_order_and_dedups() -> None:
    """按**轨迹顺序**取，同一片只留第一次（编号是"第几片"，重复会让编号错位）。"""
    a = {"number": 6, "chunk_id": "chunk-a"}
    b = {"number": 7, "chunk_id": "chunk-b"}
    seeded = _seeded_sources(_trace_with_sources([a, b]) + _trace_with_sources([a]))
    assert [item["chunk_id"] for item in seeded] == ["chunk-a", "chunk-b"]
    assert [item["number"] for item in seeded] == [6, 7]


def test_seeded_sources_ignores_steps_without_sources() -> None:
    """普通工具（列表/详情）没有 `sources` —— 不能被当成制度来源。"""
    trace = [
        {"round": 1, "kind": "tool_call", "detail": "调用 list_my_purchase_requests"},
        {"round": 1, "kind": "tool_result", "detail": "列出申请 3/3 条", "sources": None},
    ]
    assert _seeded_sources(trace) == []


def test_seeded_sources_tolerates_old_records() -> None:
    """加这个功能**之前**落库的轨迹没有 `sources` 键，读它不能抛。

    （`agent_runs.trace` 是历史数据，不是每次都能重来一遍。）
    """
    assert _seeded_sources([{"kind": "tool_result", "detail": "旧记录"}]) == []
    assert _seeded_sources(None) == []


def test_seeded_sources_skips_rows_without_chunk_id() -> None:
    """没有 `chunk_id` 的行没法去重，也不能占编号 —— 直接跳过。"""
    assert _seeded_sources(_trace_with_sources([{"number": 6}])) == []


# ---------------------------------------------------------------- ② 载荷往返


def test_source_payload_roundtrip() -> None:
    """`_source_payload` → `_source_from_payload` 必须原样还原。

    这条往返是**续跑与落库**的地基：来源存进 `agent_runs.trace`（JSONB）时是载荷形状，
    读回来要能变回 `Source`，否则引用卡片会是空的。
    """
    original = _source(number=6, chunk_id="chunk-a")
    payload = KnowledgeCoordinator._source_payload(original)
    restored = KnowledgeCoordinator._source_from_payload(payload)
    assert restored == original


def test_source_from_payload_survives_missing_fields() -> None:
    """历史载荷可能缺字段 —— 缺了给空值，**不是**让整次提问 500。"""
    restored = KnowledgeCoordinator._source_from_payload({"number": 6})
    assert restored.number == 6
    assert restored.content == ""
    assert restored.score == 0.0
