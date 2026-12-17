"""阶段 1 复杂诊断器：用合成压力暴露上下文、前缀、账本和工具结果边界。

本脚本刻意不调用真实模型：阶段 1 的第一目标是把工程边界钉住，避免把
协议/上下文/账本问题误归因成“模型能力不足”。业务、任务队列、预算和
SSE 场景继续复用既有集成测试与固定回归。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import sys
import time
from collections.abc import AsyncIterator
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx

from app.application.ports import ModelUsage

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        with contextlib.suppress(OSError, ValueError):
            _stream.reconfigure(encoding="utf-8", errors="replace")


def _sha256(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _history(size: int) -> list[Any]:
    """构造固定 10 字符消息，便于验证字符预算不会随历史规模漂移。"""

    from app.application.ports import ChatMessage

    messages: list[ChatMessage] = []
    for index in range(size // 2):
        for role in ("user", "assistant"):
            marker = "u" if role == "user" else "a"
            messages.append(ChatMessage(role=role, content=f"{index:04d}{marker}xxxxx"))
    return messages


def _check_context_scaling() -> dict[str, Any]:
    from app.domain.agent_context import select_recent_messages

    cases: list[dict[str, Any]] = []
    for size in (6, 50, 200):
        history = _history(size)
        selected = select_recent_messages(history, max_messages=4, max_chars=160)
        selected_chars = sum(len(message.content or "") for message in selected)
        contents = [message.content or "" for message in selected]
        sequences = [int(content[:4]) for content in contents]
        roles = [message.role for message in selected]
        cases.append(
            {
                "history_size": size,
                "selected_messages": len(selected),
                "selected_chars": selected_chars,
                "complete_recent_turn": len(selected) % 2 == 0
                and roles[-1] == "assistant"
                and roles[-2] == "user",
                "original_order": sequences == sorted(sequences),
                "dropped_oldest": size - len(selected),
            }
        )
    return {
        "max_messages": 4,
        "max_chars": 160,
        "cases": cases,
        "passed": all(
            case["selected_messages"] <= 4
            and case["selected_chars"] <= 160
            and case["complete_recent_turn"]
            and case["original_order"]
            for case in cases
        ),
    }


def _check_prefix_stability() -> dict[str, Any]:
    from app.application.tool_catalog import tool_specs
    from app.domain.prompts import select_prompt

    prompt = select_prompt("agent").text
    tools = [asdict(spec) for spec in tool_specs(include_policy=True)]
    repeat_prompt = select_prompt("agent").text
    repeat_tools = [asdict(spec) for spec in tool_specs(include_policy=True)]
    prompt_sha256 = _sha256(prompt)
    tools_sha256 = _sha256(tools)
    return {
        "prompt_version": select_prompt("agent").version,
        "tool_names": [spec.name for spec in tool_specs(include_policy=True)],
        "prompt_sha256": prompt_sha256,
        "repeat_prompt_sha256": _sha256(repeat_prompt),
        "tools_sha256": tools_sha256,
        "repeat_tools_sha256": _sha256(repeat_tools),
        "stable": prompt == repeat_prompt and tools == repeat_tools,
    }


class _InterleavedRetryChat:
    """确定性假模型：first 失败一次后成功；second 首次成功。"""

    name = "stage1-interleaved"
    supports_tools = False
    execution_location = "local"

    def __init__(self) -> None:
        self.first_attempts = 0

    async def stream(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        sources: list[Any],
        on_usage: Any = None,
    ) -> AsyncIterator[str]:
        _ = system_prompt, sources
        if user_prompt == "first":
            self.first_attempts += 1
            if on_usage is not None:
                on_usage(ModelUsage(prompt_tokens=self.first_attempts))
            if self.first_attempts < 2:
                raise httpx.ConnectError("stage1 forced retry")
        elif on_usage is not None:
            on_usage(ModelUsage(prompt_tokens=1))
        yield user_prompt

    async def stream_turn(self, **_: Any) -> Any:
        raise NotImplementedError("阶段 1 重试诊断只需 stream()")


async def _check_retry_isolation() -> dict[str, Any]:
    from app.infrastructure.resilient_chat import ResilientChatModel

    async def yield_to_other(_seconds: float) -> None:
        await asyncio.sleep(0)

    model = ResilientChatModel(_InterleavedRetryChat(), sleep=yield_to_other)
    first_usage: list[ModelUsage] = []
    second_usage: list[ModelUsage] = []

    async def collect(prompt: str, usage: list[ModelUsage]) -> str:
        return "".join(
            [
                piece
                async for piece in model.stream(
                    system_prompt="stage1",
                    user_prompt=prompt,
                    sources=[],
                    on_usage=usage.append,
                )
            ]
        )

    await asyncio.gather(
        collect("first", first_usage),
        collect("second", second_usage),
    )
    retry_counts = {
        "first": [item.retry_count for item in first_usage],
        "second": [item.retry_count for item in second_usage],
    }
    return {
        "retry_counts": retry_counts,
        "isolated": retry_counts == {"first": [0, 1], "second": [0]},
    }


def _check_large_tool_result() -> dict[str, Any]:
    from app.domain.tool_result_view import summarize_tool_result

    payload = {
        "total_visible": 2,
        "returned": 2,
        "requests": [
            {
                "entity_ref": "purchase-request:first",
                "code": "REQ-FIRST",
                "title": "x" * 12_000,
            },
            {
                "entity_ref": "purchase-request:second",
                "code": "REQ-SECOND",
                "title": "y" * 12_000,
            },
        ],
    }
    view = summarize_tool_result(
        payload,
        result_ref={"run_id": "stage1", "step": 4},
        tool_name="list_my_purchase_requests",
    )
    return view


async def build_report() -> dict[str, Any]:
    """执行全部合成诊断并返回机器可读报告。"""

    started = time.perf_counter()
    context_scaling = _check_context_scaling()
    prefix_stability = _check_prefix_stability()
    retry_isolation = await _check_retry_isolation()
    large_tool_result = _check_large_tool_result()
    sections = {
        "context_scaling": context_scaling,
        "prefix_stability": prefix_stability,
        "retry_isolation": retry_isolation,
        "large_tool_result": large_tool_result,
    }
    passed = (
        context_scaling["passed"]
        and prefix_stability["stable"]
        and retry_isolation["isolated"]
        and large_tool_result["truncated"]
        and large_tool_result["facts"].get("entity_refs") is not None
    )
    return {
        "suite": "stage1-synthetic-boundaries-v1",
        "created_at": time.time(),
        "duration_ms": round((time.perf_counter() - started) * 1000, 3),
        "passed": passed,
        **sections,
    }


def save_report(report: dict[str, Any], path: Path, *, overwrite: bool = False) -> bool:
    """保存诊断证据；默认拒绝覆盖，避免破坏历史对照。"""

    if path.exists() and not overwrite:
        raise FileExistsError(f"诊断证据已存在：{path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return True


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save", type=Path)
    parser.add_argument("--overwrite", action="store_true")
    return parser.parse_args()


async def _run(save: Path | None, overwrite: bool) -> int:
    report = await build_report()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if save is not None:
        save_report(report, save, overwrite=overwrite)
        print(f"saved={save}")
    return 0 if report["passed"] else 1


def main() -> int:
    args = _parse_args()
    return asyncio.run(_run(args.save, args.overwrite))


if __name__ == "__main__":
    raise SystemExit(main())
