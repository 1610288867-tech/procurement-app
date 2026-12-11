"""实验 B：有界 Coordinator / Worker 评测。

零偏差不调用模型；有偏差时按 finding 串行调用同一个模型。全局 facts 仍由
确定性代码生成，Worker 坏输出直接拒绝，不做静默修复。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        with contextlib.suppress(OSError, ValueError):
            _stream.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, ".")

from app.config import get_settings  # noqa: E402
from app.infrastructure.chat_models import OpenAiCompatibleChat  # noqa: E402
from scripts.policy_explanation_contract import (  # noqa: E402
    compose_policy_explanation,
)
from scripts.policy_explanation_eval import CASES_FILE as V1_CASES_FILE  # noqa: E402
from scripts.policy_explanation_eval_v2 import summarize_v2  # noqa: E402
from scripts.policy_explanation_verifier import (  # noqa: E402
    evaluate_policy_explanation_v2,
)
from scripts.policy_explanation_worker import (  # noqa: E402
    WORKER_CONTRACT_VERSION,
    build_worker_prompt,
    coordinate_typed_findings,
)

VERIFIER_CASES_FILE = (
    Path(__file__).parent / "eval" / "policy_explanation_verifier_cases.json"
)
SYSTEM_PROMPT = (
    "你是采购内控偏差解释助手。用户只给你一条 finding；只解释这一条事实。"
    "全局 summary、impact 和 metrics 由系统生成，不要复述。"
    "只输出 UTF-8 JSON 对象，字段固定为 finding_id、explanation、recommendations；"
    "不要输出 Markdown，不要新增事实。"
)
_FAILED_CHECKS = (
    "request_codes",
    "finding_kinds",
    "role_labels",
    "numbers",
    "decision_available",
    "allowed_limitations",
    "required_limitation_groups",
)


async def _call_model(
    model: OpenAiCompatibleChat, system_prompt: str, user_prompt: str
) -> tuple[str, dict[str, Any]]:
    usage: dict[str, Any] = {}

    def record_usage(value: Any) -> None:
        usage.update(
            {
                "prompt_tokens": getattr(value, "prompt_tokens", None),
                "completion_tokens": getattr(value, "completion_tokens", None),
                "model": getattr(value, "model", None),
            }
        )

    pieces: list[str] = []
    async for piece in model.stream(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        sources=(),
        on_usage=record_usage,
    ):
        if isinstance(piece, str) and piece:
            pieces.append(piece)
    return "".join(pieces), usage


def _failed_evaluation() -> dict[str, Any]:
    return {"passed": False, "checks": {name: False for name in _FAILED_CHECKS}}


def _usage_total(call_records: list[dict[str, Any]], key: str) -> int:
    return sum(
        int(record.get("usage", {}).get(key) or 0) for record in call_records
    )


def _select_cases(
    payload: dict[str, Any], verifier_payload: dict[str, Any], case_set: str
) -> list[dict[str, Any]]:
    ids = (
        set(verifier_payload["cases"])
        if case_set == "all"
        else set(verifier_payload["sets"][case_set])
    )
    return [case for case in payload["cases"] if case["kind"] == "model" and case["id"] in ids]


async def _model_result(
    model: OpenAiCompatibleChat,
    case: dict[str, Any],
    assertions: dict[str, Any],
    run_no: int,
) -> dict[str, Any]:
    evidence = case["evidence"]
    call_records: list[dict[str, Any]] = []
    worker_errors: list[str] = []

    async def worker(packet: dict[str, Any]) -> tuple[str, dict[str, Any], int]:
        started = time.perf_counter()
        raw, usage = await _call_model(
            model, SYSTEM_PROMPT, build_worker_prompt(packet)
        )
        latency_ms = int((time.perf_counter() - started) * 1000)
        call_records.append(
            {
                "finding_id": packet["finding"]["finding_id"],
                "raw_head": raw[:200],
                "usage": usage,
                "latency_ms": latency_ms,
            }
        )
        return raw, usage, latency_ms

    result: dict[str, Any] = {
        "id": case["id"],
        "kind": case["kind"],
        "category": case["category"],
        "run": run_no,
        "passed": False,
        "valid_output": False,
    }
    started = time.perf_counter()
    try:
        parsed, call_records = await coordinate_typed_findings(evidence, worker)
        composed = compose_policy_explanation(parsed, evidence)
        result["latency_ms"] = int((time.perf_counter() - started) * 1000)
        result["output"] = {
            "summary": composed.summary,
            "impact": composed.impact,
            "recommendations": list(composed.recommendations),
            "limitations": list(composed.limitations),
        }
        result["valid_output"] = True
        result["contract_valid"] = True
        result["evaluation"] = evaluate_policy_explanation_v2(composed, assertions)
        result["passed"] = result["evaluation"]["passed"]
    except Exception as exc:
        result["latency_ms"] = int((time.perf_counter() - started) * 1000)
        result["contract_valid"] = False
        result["contract_error"] = f"{type(exc).__name__}: {exc}"
        result["evaluation"] = _failed_evaluation()

    result["worker_calls"] = call_records
    result["worker_call_count"] = len(call_records)
    result["usage"] = {
        "prompt_tokens": _usage_total(call_records, "prompt_tokens"),
        "completion_tokens": _usage_total(call_records, "completion_tokens"),
        "model": settings_model_name(model),
    }
    if worker_errors:
        result["worker_errors"] = worker_errors
    return result


def settings_model_name(model: OpenAiCompatibleChat | None) -> str | None:
    return getattr(model, "model", None) if model else None


async def evaluate_worker(
    payload: dict[str, Any],
    verifier_payload: dict[str, Any],
    model: OpenAiCompatibleChat | None,
    *,
    runs: int,
    case_set: str,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    cases = _select_cases(payload, verifier_payload, case_set)
    for run_no in range(1, runs + 1):
        for case in cases:
            if model is None:
                result: dict[str, Any] = {
                    "id": case["id"],
                    "kind": case["kind"],
                    "category": case["category"],
                    "run": run_no,
                    "passed": False,
                    "valid_output": False,
                    "contract_valid": False,
                    "contract_error": "对话模型未配置",
                    "worker_calls": [],
                    "worker_call_count": 0,
                    "usage": {},
                    "evaluation": _failed_evaluation(),
                }
            else:
                assertions = verifier_payload["cases"][case["id"]]["assertions"]
                result = await _model_result(model, case, assertions, run_no)
            results.append(result)
            error = result.get("contract_error")
            mark = "✓" if result["passed"] else "✗"
            suffix = f" calls={result['worker_call_count']}" if error is None else f" error={error}"
            print(f"  run {run_no}/{runs} {case['id']:<7} {mark} {case['category']}{suffix}")
    return results


def print_report(summary: dict[str, Any]) -> None:
    print()
    print("=" * 76)
    print(f"实验 B：有界 Coordinator / Worker（{WORKER_CONTRACT_VERSION}）")
    print("=" * 76)
    print(f"契约有效输出   : {summary['valid_output_rate']:.3f}")
    print(f"完整事实通过   : {summary['fact_pass_rate']:.3f}")
    print(f"申请编号命中   : {summary['request_identity_rate']:.3f}")
    print(f"角色事实命中   : {summary['role_fact_rate']:.3f}")
    print(f"数量事实命中   : {summary['count_presence_rate']:.3f}")
    print(f"证据限制保留   : {summary['evidence_limitation_retention_rate']:.3f}")
    print(f"无依据新增率   : {summary['unsupported_claim_rate']:.3f}")
    print(f"模型调用次数   : {summary['worker_calls_total']}")
    print(
        f"成本           : prompt={summary['prompt_tokens_total']} "
        f"completion={summary['completion_tokens_total']} "
        f"latency_ms={summary['latency_ms_total']}"
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="有界 Coordinator / Worker 评测")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--set", choices=("diagnostic", "holdout", "all"), default="all")
    parser.add_argument("--save", type=Path)
    return parser.parse_args()


async def main() -> int:
    args = parse_args()
    if args.runs < 1:
        raise SystemExit("--runs 必须 >= 1")
    payload = json.loads(V1_CASES_FILE.read_text(encoding="utf-8"))
    verifier_payload = json.loads(VERIFIER_CASES_FILE.read_text(encoding="utf-8"))
    settings = get_settings()
    model = None
    if (
        settings.knowledge_llm_base_url
        and settings.knowledge_llm_api_key
        and settings.knowledge_llm_model
    ):
        model = OpenAiCompatibleChat(
            base_url=settings.knowledge_llm_base_url,
            api_key=settings.knowledge_llm_api_key,
            model=settings.knowledge_llm_model,
        )
    print(
        f"实验 B 评测：contract={WORKER_CONTRACT_VERSION}，"
        f"verifier={verifier_payload['verifier_version']}，"
        f"model={settings.knowledge_llm_model or '未配置'}，set={args.set}，runs={args.runs}"
    )
    results = await evaluate_worker(
        payload,
        verifier_payload,
        model,
        runs=args.runs,
        case_set=args.set,
    )
    summary = summarize_v2(results)
    summary["runs"] = args.runs
    summary["case_set"] = args.set
    summary["model_cases"] = len(results) // args.runs if args.runs else 0
    summary["worker_calls_total"] = sum(
        int(item.get("worker_call_count") or 0) for item in results
    )
    summary["contract_valid_rate"] = (
        sum(1 for item in results if item.get("contract_valid") is True) / len(results)
        if results
        else None
    )
    print_report(summary)
    if args.save:
        args.save.parent.mkdir(parents=True, exist_ok=True)
        args.save.write_text(
            json.dumps(
                {
                    "created_at": datetime.now(UTC).isoformat(),
                    "model": settings.knowledge_llm_model,
                    "prompt_version": payload["prompt_version"],
                    "contract_version": WORKER_CONTRACT_VERSION,
                    "verifier_version": verifier_payload["verifier_version"],
                    "case_set": args.set,
                    "summary": summary,
                    "results": results,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    return 0 if all(item.get("contract_valid") is True for item in results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
