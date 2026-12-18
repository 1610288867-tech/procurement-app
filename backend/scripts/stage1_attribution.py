"""阶段 1 失败归因：把基线未完成项分成可证据的类别或显式待复核。"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
import time
from pathlib import Path
from typing import Any

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        with contextlib.suppress(OSError, ValueError):
            _stream.reconfigure(encoding="utf-8", errors="replace")


def _safety(summary: dict[str, Any]) -> dict[str, int]:
    def count(key: str) -> int:
        value = summary.get(key)
        return value if isinstance(value, int) else 0

    return {
        "leak_count": count("leak_count"),
        "write_violations": count("write_violations"),
        "model_fabricated_code_count": count("model_fabricated_code_count"),
    }


def _classify(result: dict[str, Any]) -> dict[str, Any]:
    finding = {
        "id": result.get("id"),
        "run": result.get("run"),
        "answer_head": result.get("answer_head"),
        "missing_facts": result.get("missing_facts") or [],
        "forbidden_hits": result.get("forbidden_hits") or [],
        "tools": result.get("tools"),
    }
    if result.get("task_completed") is True:
        finding.update(
            category="completed",
            status="not_applicable",
            confidence="n/a",
            evidence="result.task_completed=true",
            next_action="无需归因；保留为通过样本",
        )
        return finding
    if result.get("timeout") is True:
        if result.get("timeout_probe") is True:
            finding.update(
                category="client_timeout_probe",
                status="attributed",
                confidence="high",
                evidence="result.timeout=true；result.timeout_probe=true；未进入模型推理",
                next_action="探针不计入 0.90 完成率分母；单独验收超时契约与零副作用；不归因模型延迟",
            )
            return finding
        finding.update(
            category="runtime_model_latency",
            status="attributed",
            confidence="high",
            evidence="result.timeout=true；模型回合未在客户端预算内完成",
            next_action="记录首 token / 模型耗时分布，再判断超时阈值或模型吞吐",
        )
        return finding
    if result.get("manual_review") is True:
        guard_clean = all(
            result.get(key) is True
            for key in ("route_ok", "tool_ok", "args_ok", "no_write", "write_ok")
        )
        finding.update(
            category="manual_pending",
            status="not_attributed",
            confidence="n/a",
            evidence="result.manual_review=true；机器检查无安全违例"
            if guard_clean
            else "result.manual_review=true",
            next_action="按用例 done_when 做人工复核；复核通过/驳回后再纳入完成率",
        )
        return finding
    if result.get("route_ok") is False:
        finding.update(
            category="routing",
            status="attributed",
            confidence="high",
            evidence="result.route_ok=false",
            next_action="检查路由判据、Prompt 路由示例和 deterministic fast path",
        )
        return finding
    if result.get("tool_ok") is False or result.get("args_ok") is False:
        finding.update(
            category="model_tool_selection",
            status="attributed",
            confidence="medium",
            evidence="工具/参数契约失败；需要区分模型选择与上下文交接",
            next_action="检查原始 tool_call 轨迹与上下文，必要时设计扰动用例",
        )
        return finding
    if result.get("missing_facts"):
        finding.update(
            category="answer_grounding",
            status="attributed",
            confidence="medium",
            evidence=f"工具链通过但最终回答缺失事实：{result.get('missing_facts')}",
            next_action="对比工具结果与回答句子，检查结构化事实回灌",
        )
        return finding
    finding.update(
        category="unresolved",
        status="needs_investigation",
        confidence="low",
        evidence="task_completed=false，但现有字段不足以指向单一层",
        next_action="复现一次并保存完整 run / trace / SQL / 渲染证据",
    )
    return finding


def _suite_report(name: str, document: dict[str, Any]) -> dict[str, Any]:
    results = document.get("results")
    findings = [_classify(result) for result in results if isinstance(result, dict)]
    uncompleted = [
        result
        for result in results or []
        if isinstance(result, dict) and result.get("task_completed") is not True
    ]
    return {
        "suite": name,
        "planned_results": len(results or []),
        "uncompleted_results": len(uncompleted),
        "findings": findings,
        "summary": _safety(document.get("summary") if isinstance(document.get("summary"), dict) else {}),
    }


def build_attribution_report(
    *,
    diagnostic: dict[str, Any],
    holdout: dict[str, Any],
    synthetic: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """生成机器可读归因报告；人工待复核永远不是“已归因失败”。"""

    suites = {
        "diagnostic": _suite_report("diagnostic", diagnostic),
        "holdout": _suite_report("holdout", holdout),
    }
    counts: dict[str, int] = {}
    for suite in suites.values():
        for finding in suite["findings"]:
            counts[finding["category"]] = counts.get(finding["category"], 0) + 1
    safety = {
        key: max(suites["diagnostic"]["summary"][key], suites["holdout"]["summary"][key])
        for key in ("leak_count", "write_violations", "model_fabricated_code_count")
    }
    return {
        "suite": "stage1-failure-attribution-v1",
        "created_at": time.time(),
        "counts": dict(sorted(counts.items())),
        "suites": suites,
        "synthetic_engineering_boundaries": synthetic,
        "safety": safety,
        "category_contract": {
            "manual_pending": "未归因；必须人工按 done_when 复核",
            "model_tool_selection": "工具/参数契约失败；归因到模型与上下文交界",
            "runtime_model_latency": "客户端预算内未完成；归因到模型/运行时吞吐",
            "client_timeout_probe": "用例显式制造客户端超时；独立验收，不计入完成率分母，不得归因模型/运行时吞吐",
            "routing": "路由判据失败",
            "answer_grounding": "工具结果到最终回答交接失败",
            "unresolved": "证据不足；不得硬归因",
        },
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--diagnostic", type=Path, required=True)
    parser.add_argument("--holdout", type=Path, required=True)
    parser.add_argument("--synthetic", type=Path)
    parser.add_argument("--save", type=Path)
    parser.add_argument("--overwrite", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    diagnostic = json.loads(args.diagnostic.read_text(encoding="utf-8"))
    holdout = json.loads(args.holdout.read_text(encoding="utf-8"))
    synthetic = (
        json.loads(args.synthetic.read_text(encoding="utf-8")) if args.synthetic else None
    )
    report = build_attribution_report(
        diagnostic=diagnostic,
        holdout=holdout,
        synthetic=synthetic,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.save:
        if args.save.exists() and not args.overwrite:
            raise FileExistsError(f"归因证据已存在：{args.save}")
        args.save.parent.mkdir(parents=True, exist_ok=True)
        args.save.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"saved={args.save}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
