"""偏差解释验证器 v2 评测与基线重建。

复用 `policy-explanation@1` 的 Prompt 和生产输出契约；评分改为
`policy-explanation-verifier@2` 的用例型事实断言。脚本不写业务数据。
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
from app.domain.policy_explanation import (  # noqa: E402
    PolicyExplanationError,
    build_policy_explanation,
)
from app.infrastructure.chat_models import OpenAiCompatibleChat  # noqa: E402
from scripts.policy_explanation_eval import (  # noqa: E402
    CASES_FILE as V1_CASES_FILE,
)
from scripts.policy_explanation_eval import (  # noqa: E402
    _call_model,
)
from scripts.policy_explanation_verifier import evaluate_policy_explanation_v2  # noqa: E402

VERIFIER_CASES_FILE = (
    Path(__file__).parent / "eval" / "policy_explanation_verifier_cases.json"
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


def _rate(values: list[bool]) -> float | None:
    return sum(values) / len(values) if values else None


def summarize_v2(results: list[dict[str, Any]]) -> dict[str, Any]:
    model_results = [item for item in results if item.get("evaluation") is not None]
    total = len(model_results)
    checks = [
        item["evaluation"]["checks"]
        for item in model_results
        if isinstance(item.get("evaluation", {}).get("checks"), dict)
    ]

    def check_rate(name: str) -> float | None:
        return _rate([bool(item.get(name)) for item in checks])

    allowed_rate = check_rate("allowed_limitations")
    usage_values = [item["usage"] for item in model_results if isinstance(item.get("usage"), dict)]
    return {
        "total_model_executions": total,
        "valid_output_rate": _rate([item.get("valid_output") is True for item in model_results]),
        "fact_pass_rate": _rate([item["evaluation"].get("passed") is True for item in model_results]),
        "request_identity_rate": check_rate("request_codes"),
        "finding_kind_rate": check_rate("finding_kinds"),
        "role_fact_rate": check_rate("role_labels"),
        "count_presence_rate": check_rate("numbers"),
        "decision_state_rate": check_rate("decision_available"),
        "evidence_limitation_retention_rate": _rate(
            [
                bool(item.get("allowed_limitations"))
                and bool(item.get("required_limitation_groups"))
                for item in checks
            ]
        ),
        "unsupported_claim_rate": (
            1.0 - allowed_rate
            if allowed_rate is not None
            else None
        ),
        "prompt_tokens_total": sum(
            int(usage.get("prompt_tokens") or 0) for usage in usage_values
        ),
        "completion_tokens_total": sum(
            int(usage.get("completion_tokens") or 0) for usage in usage_values
        ),
        "requests_total": len(usage_values),
        "latency_ms_total": sum(int(item.get("latency_ms") or 0) for item in model_results),
    }


def _contract_result(case: dict[str, Any], run_no: int) -> dict[str, Any]:
    result: dict[str, Any] = {
        "id": case["id"],
        "kind": case["kind"],
        "category": case["category"],
        "run": run_no,
        "passed": False,
        "valid_output": False,
    }
    try:
        build_policy_explanation(
            case["raw"], allowed_request_codes=set(case["allowed_request_codes"])
        )
    except PolicyExplanationError as exc:
        result["error"] = str(exc)
        result["passed"] = case["expected_error_fragment"] in str(exc)
    else:
        result["error"] = "校验器没有拒绝坏输出"
    return result


async def _model_result(
    model: OpenAiCompatibleChat,
    case: dict[str, Any],
    assertions: dict[str, Any],
    run_no: int,
) -> dict[str, Any]:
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
        raw, usage = await _call_model(model, case)
        explanation = build_policy_explanation(
            raw, allowed_request_codes=set(case["allowed_request_codes"])
        )
        result["latency_ms"] = int((time.perf_counter() - started) * 1000)
        result["usage"] = usage
        result["raw_head"] = raw[:200]
        result["output"] = {
            "summary": explanation.summary,
            "impact": explanation.impact,
            "recommendations": list(explanation.recommendations),
            "limitations": list(explanation.limitations),
        }
        result["valid_output"] = True
        result["evaluation"] = evaluate_policy_explanation_v2(explanation, assertions)
        result["passed"] = result["evaluation"]["passed"]
    except Exception as exc:
        result["latency_ms"] = int((time.perf_counter() - started) * 1000)
        result["evaluation"] = {"passed": False, "checks": {name: False for name in _FAILED_CHECKS}}
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


def _select_cases(
    v1_payload: dict[str, Any],
    verifier_payload: dict[str, Any],
    case_set: str,
) -> list[dict[str, Any]]:
    if case_set not in {"diagnostic", "holdout", "all"}:
        raise ValueError(f"未知用例集：{case_set}")
    if case_set == "all":
        ids = set(verifier_payload["cases"])
    else:
        ids = set(verifier_payload["sets"][case_set])
    return [case for case in v1_payload["cases"] if case["id"] in ids]


async def evaluate_v2(
    payload: dict[str, Any],
    verifier_payload: dict[str, Any],
    model: OpenAiCompatibleChat | None,
    *,
    runs: int,
    case_set: str,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    cases = _select_cases(payload, verifier_payload, case_set)
    contract_cases = [case for case in payload["cases"] if case["kind"] == "contract"]
    for run_no in range(1, runs + 1):
        for case in cases:
            if case["kind"] == "contract":
                result = _contract_result(case, run_no)
            elif model is None:
                result = {
                    "id": case["id"],
                    "kind": case["kind"],
                    "category": case["category"],
                    "run": run_no,
                    "passed": False,
                    "valid_output": False,
                    "error": "对话模型未配置",
                }
            else:
                assertions = verifier_payload["cases"][case["id"]]["assertions"]
                result = await _model_result(model, case, assertions, run_no)
            results.append(result)
            mark = "✓" if result["passed"] else "✗"
            error = f" error={result['error']}" if result.get("error") else ""
            print(f"  run {run_no}/{runs} {case['id']:<7} {mark} {case['category']}{error}")
        for case in contract_cases:
            result = _contract_result(case, run_no)
            results.append(result)
            mark = "✓" if result["passed"] else "✗"
            print(f"  run {run_no}/{runs} {case['id']:<7} {mark} {case['category']}")
    return results


def print_report(model_results: list[dict[str, Any]], summary: dict[str, Any]) -> None:
    print()
    print("=" * 76)
    print("偏差解释验证器 v2 评测")
    print("=" * 76)
    print(f"有效输出       : {summary['valid_output_rate']:.3f}")
    print(f"完整事实通过   : {summary['fact_pass_rate']:.3f}")
    print(f"申请编号命中   : {summary['request_identity_rate']:.3f}")
    print(f"角色事实命中   : {summary['role_fact_rate']:.3f}")
    print(f"数量事实命中   : {summary['count_presence_rate']:.3f}")
    print(f"证据限制保留   : {summary['evidence_limitation_retention_rate']:.3f}")
    print(f"无依据新增率   : {summary['unsupported_claim_rate']:.3f}")
    print(
        f"成本           : prompt={summary['prompt_tokens_total']} "
        f"completion={summary['completion_tokens_total']} "
        f"requests={summary['requests_total']} latency_ms={summary['latency_ms_total']}"
    )
    if model_results:
        print(f"模型执行数     : {len(model_results)}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="偏差解释验证器 v2 评测")
    parser.add_argument("--runs", type=int, default=1, help="每个模型用例执行几次")
    parser.add_argument("--set", choices=("diagnostic", "holdout", "all"), default="all")
    parser.add_argument("--save", type=Path, help="把完整结果写成 JSON")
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
        f"验证器 v2 评测：prompt={payload['prompt_version']}，"
        f"verifier={verifier_payload['verifier_version']}，"
        f"model={settings.knowledge_llm_model or '未配置'}，set={args.set}，runs={args.runs}"
    )
    results = await evaluate_v2(
        payload,
        verifier_payload,
        model,
        runs=args.runs,
        case_set=args.set,
    )
    model_results = [item for item in results if item["kind"] == "model"]
    contract_results = [item for item in results if item["kind"] == "contract"]
    summary = summarize_v2(model_results)
    summary["runs"] = args.runs
    summary["case_set"] = args.set
    summary["model_cases"] = len(model_results) // args.runs if args.runs else 0
    summary["contract_pass_rate"] = (
        sum(1 for item in contract_results if item["passed"]) / len(contract_results)
        if contract_results
        else None
    )
    print_report(model_results, summary)
    if args.save:
        args.save.parent.mkdir(parents=True, exist_ok=True)
        args.save.write_text(
            json.dumps(
                {
                    "created_at": datetime.now(UTC).isoformat(),
                    "model": settings.knowledge_llm_model,
                    "prompt_version": payload["prompt_version"],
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
    return 0 if all(item["valid_output"] for item in model_results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
