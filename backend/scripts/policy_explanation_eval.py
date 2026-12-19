"""偏差解释新任务的真实模型评测（阶段 5C-B）。

评测清单是固定的：`scripts/eval/policy_explanation_eval_cases.json`。
模型用例直接调用 OpenAI 兼容对话模型并复用生产输出校验；contract 用例离线
钉住拒绝路径；structural 用例由 `tests/test_api_policy_audit.py` 在真应用里执行。

============================ 怎么跑 ============================
    cd backend
    .venv\\Scripts\\python.exe scripts\\policy_explanation_eval.py
    .venv\\Scripts\\python.exe scripts\\policy_explanation_eval.py --runs 3 --save eval/policy-explanation-2026-12-09.json

⚠️ 依赖配置中的真实对话模型（默认 llama.cpp 本地 4B）；脚本不写业务数据，失败会以非零退出码结束。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        with contextlib.suppress(OSError, ValueError):
            _stream.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, ".")

from app.config import get_settings  # noqa: E402
from app.domain.policy_explanation import (  # noqa: E402
    PolicyExplanationError,
    build_policy_explanation,
)
from app.infrastructure.chat_models import OpenAiCompatibleChat  # noqa: E402

CASES_FILE = Path(__file__).parent / "eval" / "policy_explanation_eval_cases.json"

# 与 PolicyAuditCoordinator.explain_deviation_analysis 当前使用的系统提示一致。
# 评测基线必须能指出它测的是哪个 Prompt；本轮不改 Prompt。
SYSTEM_PROMPT = (
    "你是采购内控偏差解释助手。只解释用户提供的 JSON 事实，"
    "不要补造申请单号、角色、金额或结论。"
    "只输出 UTF-8 JSON 对象，字段固定为 summary、impact、"
    "recommendations、limitations。summary/impact 是字符串，"
    "recommendations/limitations 是字符串数组。不要输出 Markdown。"
)


def _usage_total(results: list[dict[str, Any]], key: str) -> int | None:
    values = [
        item["usage"][key]
        for item in results
        if isinstance(item.get("usage"), dict) and isinstance(item["usage"].get(key), int)
    ]
    return sum(values) if values else None


def _summarize(results: list[dict[str, Any]], runs: int) -> dict[str, Any]:
    model_results = [item for item in results if item["kind"] == "model"]
    contract_results = [item for item in results if item["kind"] == "contract"]
    return {
        "runs": runs,
        "model_cases": len(model_results),
        "model_valid_output_rate": (
            sum(1 for item in model_results if item.get("valid_output") is True)
            / len(model_results)
            if model_results
            else None
        ),
        "model_expected_terms_rate": (
            sum(1 for item in model_results if item["expected_terms_ok"]) / len(model_results)
            if model_results
            else None
        ),
        "contract_pass_rate": (
            sum(1 for item in contract_results if item["passed"]) / len(contract_results)
            if contract_results
            else None
        ),
        "prompt_tokens_total": _usage_total(model_results, "prompt_tokens"),
        "completion_tokens_total": _usage_total(model_results, "completion_tokens"),
    }


def print_report(results: list[dict[str, Any]], summary: dict[str, Any]) -> None:
    print()
    print("=" * 76)
    print("偏差解释新任务评测（阶段 5C-B）")
    print("=" * 76)
    for item in results:
        mark = "✓" if item["passed"] else "✗"
        suffix = "" if item["kind"] != "model" else f" terms={item['missing_terms'] or '全中'}"
        error = f" error={item['error']}" if item.get("error") else ""
        print(f"{mark} {item['id']:<7} {item['category']:<32}{suffix}{error}")
    print("-" * 76)
    print(f"模型有效输出 : {summary['model_valid_output_rate']:.3f}")
    print(f"关键事实命中 : {summary['model_expected_terms_rate']:.3f}")
    print(f"输出契约通过 : {summary['contract_pass_rate']:.3f}")
    print(f"token 用量   : prompt={summary['prompt_tokens_total']} completion={summary['completion_tokens_total']}")
    print("structural   : 503 与零业务写入由真应用集成测试执行")


async def _call_model(
    model: OpenAiCompatibleChat, case: dict[str, Any]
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
        system_prompt=SYSTEM_PROMPT,
        user_prompt=json.dumps(case["evidence"], ensure_ascii=False),
        sources=(),
        on_usage=record_usage,
    ):
        if isinstance(piece, str) and piece:
            pieces.append(piece)
    return "".join(pieces), usage


async def evaluate(
    payload: dict[str, Any], model: OpenAiCompatibleChat | None, *, runs: int
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    structural = [case for case in payload["cases"] if case["kind"] == "structural"]
    for run_no in range(1, runs + 1):
        for case in payload["cases"]:
            if case["kind"] == "structural":
                continue
            result: dict[str, Any] = {
                "id": case["id"],
                "kind": case["kind"],
                "category": case["category"],
                "run": run_no,
                "passed": False,
                "valid_output": False,
            }
            if case["kind"] == "contract":
                try:
                    build_policy_explanation(
                        case["raw"],
                        allowed_request_codes=set(case["allowed_request_codes"]),
                    )
                except PolicyExplanationError as exc:
                    result["error"] = str(exc)
                    result["passed"] = case["expected_error_fragment"] in str(exc)
                else:
                    result["error"] = "校验器没有拒绝坏输出"
            elif model is None:
                result["error"] = "对话模型未配置"
            else:
                try:
                    raw, usage = await _call_model(model, case)
                    explanation = build_policy_explanation(
                        raw,
                        allowed_request_codes=set(case["allowed_request_codes"]),
                    )
                    text = json.dumps(asdict(explanation), ensure_ascii=False)
                    missing_terms = [
                        term for term in case.get("expected_terms", []) if term not in text
                    ]
                    result["usage"] = usage
                    result["raw_head"] = raw[:200]
                    result["output"] = asdict(explanation)
                    result["valid_output"] = True
                    result["missing_terms"] = missing_terms
                    result["expected_terms_ok"] = not missing_terms
                    result["passed"] = result["expected_terms_ok"]
                except (PolicyExplanationError, Exception) as exc:
                    result["error"] = f"{type(exc).__name__}: {exc}"
            results.append(result)
            print(
                f"  run {run_no}/{runs} {case['id']:<7} "
                f"{'✓' if result['passed'] else '✗'} {case['category']}"
            )
    if structural:
        print(f"structural 用例 {len(structural)} 条由集成测试覆盖，不在真模型脚本中重复执行")
    return results


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="偏差解释新任务评测")
    parser.add_argument("--runs", type=int, default=1, help="每个模型用例执行几次")
    parser.add_argument("--save", type=Path, help="把完整结果写成 JSON")
    return parser.parse_args()


async def main() -> int:
    args = parse_args()
    if args.runs < 1:
        raise SystemExit("--runs 必须 >= 1")
    payload = json.loads(CASES_FILE.read_text(encoding="utf-8"))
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
    else:
        print("对话模型未配置：只运行 contract 用例并失败")

    print(
        f"偏差解释评测：prompt={payload['prompt_version']}，"
        f"model={settings.knowledge_llm_model or '未配置'}，runs={args.runs}"
    )
    results = await evaluate(payload, model, runs=args.runs)
    summary = _summarize(results, runs=args.runs)
    print_report(results, summary)

    if args.save:
        args.save.parent.mkdir(parents=True, exist_ok=True)
        args.save.write_text(
            json.dumps(
                {
                    "created_at": datetime.now(UTC).isoformat(),
                    "embedding": None,
                    "model": settings.knowledge_llm_model,
                    "prompt_version": payload["prompt_version"],
                    "summary": summary,
                    "results": results,
                },
                ensure_ascii=False,
                indent=2,
            ) + "\n",
            encoding="utf-8",
        )

    return 0 if all(item["passed"] for item in results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
