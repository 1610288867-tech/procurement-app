"""AI/Agent 可观测汇总的纯口径（H-010）。

输入只允许“最近 N 条”的已知事实；缺项用 `None`/`unknown_count` 表达，
不用 0 冒充未知，也不把测试条数说成生产覆盖率。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

# ------------------------------------------------------------------ 回答类型（2C.6 / #35 + E6）

#: 正常回答（模型生成，或确定性直答命中）
ANSWER_TYPE_ANSWER = "ANSWER"
#: 抽取式降级：有检索依据但模型没参与（本地整理原文）
ANSWER_TYPE_EXTRACTIVE = "EXTRACTIVE"
#: 拒答：没有检索依据（兜底话术）或安全守卫拦下
ANSWER_TYPE_REFUSAL = "REFUSAL"
#: 支撑性追问：回答附带了"请补充…"的问题
ANSWER_TYPE_FOLLOWUP = "FOLLOWUP"
#: 闲聊
ANSWER_TYPE_SMALLTALK = "SMALLTALK"
#: 建单表单引导
ANSWER_TYPE_DRAFT_GUIDANCE = "DRAFT_GUIDANCE"
#: 回答失败
ANSWER_TYPE_FAILURE = "FAILURE"

ANSWER_TYPES: tuple[str, ...] = (
    ANSWER_TYPE_ANSWER,
    ANSWER_TYPE_EXTRACTIVE,
    ANSWER_TYPE_REFUSAL,
    ANSWER_TYPE_FOLLOWUP,
    ANSWER_TYPE_SMALLTALK,
    ANSWER_TYPE_DRAFT_GUIDANCE,
    ANSWER_TYPE_FAILURE,
)


def classify_answer_type(
    *,
    used_model: bool,
    decision_use_model: bool,
    has_support_questions: bool = False,
) -> str:
    """回答类型的**落库判据**（纯函数，唯一口径）。

    优先级：追问 > 正常 > 拒答 > 抽取降级。

    ============================ 为什么必须有这一列 ============================
    之前 `ai_metrics` 只能靠 `used_model=False` 反推"拒答"—— 闲聊、追问、
    抽取降级的 `used_model` 同样是 False，全被算进拒答，拒答数长期虚高，
    而"模型真的拒答了多少"反而看不出来（#35 的实测结论）。
    显式落类型之后，指标按列统计，旧记录（NULL）回落旧启发式。
    """
    if has_support_questions:
        return ANSWER_TYPE_FOLLOWUP
    if used_model:
        return ANSWER_TYPE_ANSWER
    if decision_use_model:
        # 有检索依据、但这次没调模型 —— 本地整理原文的抽取式降级
        return ANSWER_TYPE_EXTRACTIVE
    return ANSWER_TYPE_REFUSAL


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
    # 回答类型（2C.6 / #35 + E6）：按落库的 answer_type 统计；
    # 旧记录没有这一列（NULL）→ 回落到旧启发式，不猜类型。
    # 之前 `used_model=False` 一刀切成拒答 —— 闲聊/追问/抽取降级全是 False，
    # 拒答数长期虚高（实测结论 #35）。

    def _is_refusal(row: Mapping[str, Any]) -> bool:
        kind = row.get("answer_type")
        if kind is not None:
            return kind == ANSWER_TYPE_REFUSAL
        return row.get("used_model") is False and not str(
            row.get("content") or ""
        ).startswith("（回答失败：")

    def _is_failure(row: Mapping[str, Any]) -> bool:
        kind = row.get("answer_type")
        if kind is not None:
            return kind == ANSWER_TYPE_FAILURE
        return str(row.get("content") or "").startswith("（回答失败：")

    refusals = [row for row in chat_rows if _is_refusal(row)]
    failures = [row for row in chat_rows if _is_failure(row)]
    answer_type_counts: Counter[str] = Counter(
        str(row["answer_type"])
        for row in chat_rows
        if row.get("answer_type") is not None
    )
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
                # 失败判据（2C.6 / #35）：轨迹上的显式 `ok`（新记录），
                # 旧记录回落 payload.ok；两者都没有就**不猜**（不再按 summary
                # 文案猜 —— "工具名 失败：…"不以"失败"开头，旧判据恒 0）。
                ok = step.get("ok")
                if ok is None:
                    payload = step.get("payload")
                    if isinstance(payload, dict):
                        ok = payload.get("ok")
                if ok is False:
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
            # 按类型细分（旧记录 NULL 不进任何桶，unknown 交代清楚）
            "answer_types": [
                {"key": key, "count": count}
                for key, count in sorted(answer_type_counts.items())
            ],
            "answer_type_unknown": len(chat_rows) - sum(answer_type_counts.values()),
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
