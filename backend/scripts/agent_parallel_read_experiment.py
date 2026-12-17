"""阶段 2：只读工具并行实验；只执行数据库只读探针。"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        with contextlib.suppress(OSError, ValueError):
            _stream.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy import select  # noqa: E402

from app.database import SessionFactory  # noqa: E402


async def shared_session_probe() -> dict[str, object]:
    session = SessionFactory()
    tasks = (
        asyncio.create_task(session.execute(select(1))),
        asyncio.create_task(session.execute(select(1))),
    )
    _, pending = await asyncio.wait(
        tasks,
        return_when=asyncio.FIRST_EXCEPTION,
    )
    errors = [
        exception
        for task in tasks
        if task.done() and (exception := task.exception()) is not None
    ]
    if errors:
        exc = errors[0]
        for task in pending:
            task.cancel()
        for task in pending:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        with contextlib.suppress(Exception):
            await session.rollback()
        with contextlib.suppress(Exception):
            await session.close()
        return {
            "completed": False,
            "error_type": type(exc).__name__,
            "error": str(exc)[:300],
        }
    await session.close()
    return {"completed": True, "error_type": None}


async def independent_session_probe(*, parallel: bool, repeats: int = 5) -> dict[str, object]:
    durations: list[float] = []
    results: list[list[int]] = []

    async def read_one() -> int:
        async with SessionFactory() as session:
            return int((await session.scalar(select(1))) or 0)

    for _ in range(repeats):
        started = time.perf_counter()
        if parallel:
            values = list(await asyncio.gather(read_one(), read_one()))
        else:
            values = [await read_one(), await read_one()]
        durations.append(round((time.perf_counter() - started) * 1000, 3))
        results.append(values)
    return {
        "parallel": parallel,
        "durations_ms": durations,
        "results": results,
        "mean_duration_ms": round(sum(durations) / len(durations), 3),
    }


async def main() -> int:
    shared = await shared_session_probe()
    serial = await independent_session_probe(parallel=False)
    parallel = await independent_session_probe(parallel=True)
    identical = serial["results"] == parallel["results"]
    report = {
        "created_at": datetime.now(UTC).isoformat(),
        "scope": "PostgreSQL read-only concurrency probe; no Agent code changed",
        "shared_async_session": shared,
        "independent_sessions": {"serial": serial, "parallel": parallel},
        "quality": {
            "identical_results": identical,
            "serial_results": serial["results"],
            "parallel_results": parallel["results"],
        },
        "decision": "REJECT_CURRENT_RUNTIME",
        "reason": (
            "独立会话只读探针可以缩短等待时间，但现有 Agent 工具共享 AsyncSession，"
            "不能据此直接并行；search_policy 还共享引用编号状态。"
        ),
        "adoption_conditions": [
            "每个并行调用使用独立数据库会话和协调者实例",
            "search_policy 保持串行或改为无共享编号的独立上下文",
            "工具结果按原调用顺序落 trace 并复测任务质量、token 与延迟",
        ],
    }
    target = Path(__file__).parent / "eval" / "agent-parallel-read-experiment-2026-12-15.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"decision": report["decision"], "shared": shared, "identical": identical}, ensure_ascii=False))
    print(f"已保存：{target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
