"""阶段 1 复杂诊断器的合成压力契约（不调用真实模型）。"""

from __future__ import annotations

import json

import pytest

from scripts.stage1_diagnostic import build_report, save_report

pytestmark = pytest.mark.unit


async def test_report_bounds_6_50_and_200_message_histories() -> None:
    """长会话裁剪必须在 6/50/200 条下都保持消息数与字符预算有界。"""

    report = await build_report()
    cases = report["context_scaling"]["cases"]

    assert [case["history_size"] for case in cases] == [6, 50, 200]
    for case in cases:
        assert case["selected_messages"] == 4
        assert case["selected_chars"] == 40
        assert case["complete_recent_turn"] is True
        assert case["original_order"] is True


async def test_report_detects_unstable_prompt_or_tool_prefix() -> None:
    """同一请求内重复生成的 Prompt 与工具声明必须逐字节稳定。"""

    report = await build_report()
    prefix = report["prefix_stability"]

    assert prefix["stable"] is True
    assert prefix["prompt_sha256"] == prefix["repeat_prompt_sha256"]
    assert prefix["tools_sha256"] == prefix["repeat_tools_sha256"]


async def test_report_keeps_concurrent_retry_ledgers_isolated() -> None:
    """两个并发请求交错重试时，不能把一方的重试次数写进另一方账本。"""

    report = await build_report()
    retry = report["retry_isolation"]

    assert retry["isolated"] is True
    assert retry["retry_counts"] == {"first": [0, 1], "second": [0]}


async def test_report_keeps_large_tool_result_reference_and_facts() -> None:
    """大工具结果截断后仍必须保留总数、实体引用和续读位置。"""

    report = await build_report()
    view = report["large_tool_result"]

    assert view["truncated"] is True
    assert view["count"] == 2
    assert view["result_ref"] == {"run_id": "stage1", "step": 4}
    assert view["facts"]["entity_refs"] == ["purchase-request:first", "purchase-request:second"]
    assert len(json.dumps(view, ensure_ascii=False)) < 12_000


async def test_save_refuses_to_overwrite_existing_evidence(tmp_path) -> None:
    """基线/诊断证据默认不可覆盖；显式 overwrite 才允许替换。"""

    report = await build_report()
    path = tmp_path / "stage1.json"
    assert save_report(report, path) is True
    with pytest.raises(FileExistsError):
        save_report(report, path)
    assert save_report(report, path, overwrite=True) is True
