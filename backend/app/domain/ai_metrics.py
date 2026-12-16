"""AI/Agent 可观测汇总的纯口径（H-010）。

输入只允许“最近 N 条”的已知事实；缺项用 `None`/`unknown_count` 表达，
不用 0 冒充未知，也不把测试条数说成生产覆盖率。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any


def _int(row: Mapping[str, Any], key: str) -> int | None:
    value = row.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _float(row: Mapping[str, Any], key: str) -> float | None:
    value = row.get(key)
    return value if isinstance(value, int | float) and not isinstance(value, bool) else None


def _bucket(values: Sequence[int | float | None]) -> dict[str, Any]:
    known = [value for value in values if value is not None]
    return {
        "known_count": len(known),
        "unknown_count": len(values) - len(known),
        "total": sum(float(value) for value in known) if known else None,
        "average": (
            round(sum(float(value) for value in known) / len(known), 2)
            if known
            else None
        ),
    }


def build_ai_metrics(
    *,
    chat_rows: Sequence[Mapping[str, Any]],
    agent_rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """把最近回答与 Agent 运行聚合为一版面板事实。"""
    used_model_rows = [row for row in chat_rows if row.get("used_model") is True]
    refusals = [
        row
        for row in chat_rows
        if row.get("used_model") is False
        and not str(row.get("content") or "").startswith("（回答失败：")
    ]
    failures = [
        row
        for row in chat_rows
        if str(row.get("content") or "").startswith("（回答失败：")
    ]
    tool_counts: Counter[str] = Counter()
    tool_failures: Counter[str] = Counter()
    tool_durations: list[float | None] = []
    stop_reasons: Counter[str] = Counter()
    model_retries = 0
    model_calls_with_ledger = 0
    cached_tokens: list[int | None] = []

    for row in agent_rows:
        stop_reasons[str(row.get("status") or "UNKNOWN")] += 1
        reason = row.get("stop_reason")
        if reason:
            stop_reasons[f"stop:{reason}"] += 1
        raw_trace = row.get("trace")
        for step in raw_trace if isinstance(raw_trace, list) else []:
            if not isinstance(step, dict):
                continue
            if step.get("kind") == "tool_call":
                name = str(step.get("tool") or "unknown")
                tool_counts[name] += 1
            if step.get("kind") == "tool_result":
                tool_durations.append(_float(step, "duration_ms"))
                payload = step.get("payload")
                if isinstance(payload, dict) and payload.get("ok") is False or str(step.get("detail") or "").startswith("失败"):
                    tool_failures[str(step.get("tool") or "unknown")] += 1
            if step.get("model_request_seq") is not None:
                model_calls_with_ledger += 1
                model_retries += max(0, _int(step, "model_retry_count") or 0)
                cached_tokens.append(_int(step, "cached_input_tokens"))

    return {
        "scope": {"chat_messages": len(chat_rows), "agent_runs": len(agent_rows)},
        "chat": {
            "answers": len(chat_rows),
            "model_answers": len(used_model_rows),
            "refusals": len(refusals),
            "failures": len(failures),
            "citation_problem_messages": sum(
                1
                for row in chat_rows
                if isinstance(row.get("citation_problems"), list)
                and row["citation_problems"]
            ),
            "retrieval_ms": _bucket(
                [_float(row, "retrieval_ms") for row in chat_rows]
            ),
            "model_ms": _bucket([_float(row, "model_ms") for row in chat_rows]),
            "prompt_tokens": _bucket(
                [_int(row, "prompt_tokens") for row in chat_rows]
            ),
            "completion_tokens": _bucket(
                [_int(row, "completion_tokens") for row in chat_rows]
            ),
            "estimated_cost_micros": _bucket(
                [_int(row, "estimated_cost_micros") for row in chat_rows]
            ),
        },
        "agent": {
            "runs": len(agent_rows),
            "model_calls_with_ledger": model_calls_with_ledger,
            "model_retries": model_retries,
            "cached_input_tokens": _bucket(cached_tokens),
            "tools": [
                {
                    "name": name,
                    "calls": tool_counts[name],
                    "failures": tool_failures[name],
                }
                for name in sorted(tool_counts)
            ],
            "tool_duration_ms": _bucket(tool_durations),
            "stop_reasons": [
                {"key": key, "count": count}
                for key, count in sorted(stop_reasons.items())
            ],
        },
    }


__all__ = ["build_ai_metrics"]
