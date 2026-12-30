"""H-010 的账本、工具结果边界与面板口径。"""

from __future__ import annotations

import json
import uuid

import pytest
from httpx import AsyncClient

from app.domain.ai_metrics import build_ai_metrics, classify_answer_type
from app.domain.tool_result_view import (
    INLINE_BUDGET_CHARS,
    compact_tool_result_for_model,
    summarize_tool_result,
)
from app.infrastructure.chat_models import _parse_usage_line


def test_openai_usage_parses_cache_without_faking_zero() -> None:
    line = (
        'data: {"model":"remote","choices":[],"usage":{"prompt_tokens":100,'
        '"completion_tokens":20,"prompt_tokens_details":{"cached_tokens":64}}}'
    )
    usage = _parse_usage_line(line)
    assert usage is not None
    assert usage.prompt_tokens == 100
    assert usage.completion_tokens == 20
    assert usage.cached_input_tokens == 64
    assert usage.retry_count == 0


def test_large_tool_result_keeps_reference_and_explicit_truncation() -> None:
    payload = {"items": [{"content": "x" * 20_000}], "total_visible": 1}
    run_id = str(uuid.uuid4())
    view = summarize_tool_result(
        payload,
        result_ref={"run_id": run_id, "step": 1},
    )
    encoded = json.dumps(view, ensure_ascii=False)
    assert view["truncated"] is True
    assert view["count"] == 1
    assert view["result_ref"] == {"run_id": run_id, "step": 1}
    assert len(encoded) < INLINE_BUDGET_CHARS
    assert view["summary_chars"] > INLINE_BUDGET_CHARS


def test_large_list_tool_result_preserves_facts_and_continuation() -> None:
    payload = {
        "total_visible": 3,
        "returned": 2,
        "requests": [
            {
                "entity_ref": "purchase-request:first",
                "code": "REQ-1",
                "title": "x" * 12_000,
            },
            {
                "entity_ref": "purchase-request:second",
                "code": "REQ-2",
                "title": "y" * 12_000,
            },
        ],
    }
    result_ref = {"run_id": "run-1", "step": 2}

    view = summarize_tool_result(
        payload,
        result_ref=result_ref,
        tool_name="list_my_purchase_requests",
    )

    assert view["truncated"] is True
    assert view["count"] == 3
    assert view["result_ref"] == result_ref
    assert view["facts"] == {
        "total_visible": 3,
        "returned": 2,
        "codes": ["REQ-1", "REQ-2"],
        "entity_refs": ["purchase-request:first", "purchase-request:second"],
    }


def test_compact_list_observation_drops_redundant_fields() -> None:
    payload = {
        "total_visible": 1,
        "returned": 1,
        "offset": 0,
        "requests": [
            {
                "entity_ref": "purchase-request:abc",
                "code": "REQ-1",
                "title": "打印机",
                "status": "DRAFT",
                "amount": "50.00 元",
                "amount_fen": 5000,
                "urgency": "NORMAL",
                "created_at": "2026-12-19T00:00:00+00:00",
                "submitted_at": "",
            }
        ],
    }
    compacted = compact_tool_result_for_model(payload, "list_my_purchase_requests")
    row = compacted["requests"][0]
    assert row["code"] == "REQ-1" and row["amount"] == "50.00 元"
    assert "amount_fen" not in row and "urgency" not in row
    assert "created_at" not in row and "submitted_at" not in row
    assert payload["requests"][0]["amount_fen"] == 5000


def test_ai_metrics_separates_unknown_from_zero() -> None:
    chat = [
        {
            "content": "回答",
            "used_model": True,
            "citation_problems": [],
            "retrieval_ms": 10,
            "model_ms": None,
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "estimated_cost_micros": None,
        },
        {"content": "（回答失败：timeout）", "used_model": False},
    ]
    agent = [
        {
            "status": "FINISHED",
            "stop_reason": "answered",
            "trace": [
                {"kind": "tool_call", "tool": "list_my_purchase_requests"},
                {
                    "kind": "tool_result",
                    "tool": "list_my_purchase_requests",
                    "detail": "列出申请 1/1 条",
                    "duration_ms": 12.5,
                    "model_request_seq": 1,
                    "model_retry_count": 1,
                    "cached_input_tokens": None,
                }
            ],
        }
    ]
    body = build_ai_metrics(chat_rows=chat, agent_rows=agent)
    assert body["chat"]["failures"] == 1
    assert body["chat"]["model_ms"]["unknown_count"] == 2
    assert body["chat"]["estimated_cost_micros"]["unknown_count"] == 2
    assert body["agent"]["model_retries"] == 1
    assert body["agent"]["cached_input_tokens"]["unknown_count"] == 1
    assert body["agent"]["tools"] == [
        {"name": "list_my_purchase_requests", "calls": 1, "failures": 0}
    ]


@pytest.mark.integration
async def test_admin_metrics_panel_returns_complete_contract(
    admin_client: AsyncClient,
) -> None:
    response = await admin_client.get("/api/v1/admin/ai-metrics")
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"scope", "chat", "agent"}
    assert set(body["chat"]) >= {"answers", "refusals", "failures", "model_ms"}
    assert set(body["agent"]) >= {"runs", "model_retries", "stop_reasons"}


@pytest.mark.unit
def test_ai_metrics_counts_by_answer_type_and_tool_ok() -> None:
    """按 answer_type 统计 + 工具失败看轨迹上的 `ok`（2C.6 / #35 + E6）。

    之前：`used_model=False` 一刀切成拒答（闲聊/追问/抽取全算进去）；
    工具失败靠 summary 文案猜（"工具名 失败：…"不以"失败"开头，恒 0）。
    """
    chat = [
        # 有显式类型：各归各桶
        {"content": "回答", "used_model": True, "answer_type": "ANSWER"},
        {"content": "您好，我是采购助手", "used_model": False, "answer_type": "SMALLTALK"},
        {"content": "（追问）", "used_model": False, "answer_type": "FOLLOWUP"},
        {
            "content": "制度里没有整理出原文",
            "used_model": False,
            "answer_type": "EXTRACTIVE",
        },
        {"content": "制度中没有找到相关规定", "used_model": False, "answer_type": "REFUSAL"},
        {"content": "（回答失败：超时）", "used_model": False, "answer_type": "FAILURE"},
        # 旧记录（NULL）回落旧启发式
        {"content": "旧兜底话术", "used_model": False, "answer_type": None},
        {"content": "（回答失败：旧格式）", "used_model": False, "answer_type": None},
    ]
    agent = [
        {
            "status": "FINISHED",
            "trace": [
                {"kind": "tool_call", "tool": "search_policy"},
                {"kind": "tool_result", "tool": "search_policy", "ok": False,
                 "detail": "search_policy 失败：索引不可用"},
                {"kind": "tool_call", "tool": "list_my_purchase_requests"},
                {"kind": "tool_result", "tool": "list_my_purchase_requests", "ok": True,
                 "detail": "列出申请 1/1 条"},
                # 旧记录：没有 ok，回落 payload.ok
                {"kind": "tool_call", "tool": "get_purchase_request"},
                {"kind": "tool_result", "tool": "get_purchase_request",
                 "payload": {"ok": False}, "detail": "get_purchase_request 失败：没有这单"},
            ],
        }
    ]
    body = build_ai_metrics(chat_rows=chat, agent_rows=agent)
    chat_metrics = body["chat"]
    # 拒答只有 1 条显式 + 1 条旧记录兜底 —— 闲聊/追问/抽取/失败都不再算拒答
    assert chat_metrics["refusals"] == 2, chat_metrics["refusals"]
    assert chat_metrics["failures"] == 2, chat_metrics["failures"]
    types = {item["key"]: item["count"] for item in chat_metrics["answer_types"]}
    assert types == {
        "ANSWER": 1,
        "EXTRACTIVE": 1,
        "FAILURE": 1,
        "FOLLOWUP": 1,
        "REFUSAL": 1,
        "SMALLTALK": 1,
    }
    assert chat_metrics["answer_type_unknown"] == 2
    tools = {item["name"]: item["failures"] for item in body["agent"]["tools"]}
    assert tools == {"search_policy": 1, "list_my_purchase_requests": 0,
                     "get_purchase_request": 1}


@pytest.mark.unit
def test_classify_answer_type_priority() -> None:
    """分类纯函数的优先级：追问 > 正常 > 拒答（无依据）> 抽取降级。"""
    assert classify_answer_type(used_model=True, decision_use_model=True) == "ANSWER"
    assert (
        classify_answer_type(used_model=False, decision_use_model=False) == "REFUSAL"
    )
    assert (
        classify_answer_type(used_model=False, decision_use_model=True) == "EXTRACTIVE"
    )
    assert (
        classify_answer_type(
            used_model=True, decision_use_model=True, has_support_questions=True
        )
        == "FOLLOWUP"
    )
