"""阶段 1 资源趋势采样：汇总 API 进程内存、DB 查询/连接与慢查询。"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import re
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from sqlalchemy import text

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        with contextlib.suppress(OSError, ValueError):
            _stream.reconfigure(encoding="utf-8", errors="replace")


_PROM_LINE = re.compile(
    r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{[^}]*\})?\s+(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)$"
)


def summarize_metrics(metrics_text: str, *, database_connections: dict[str, int]) -> dict[str, Any]:
    """汇总采样需要的 Prometheus 计数；多标签计数逐行相加。"""

    values: dict[str, float] = {}
    for line in metrics_text.splitlines():
        match = _PROM_LINE.match(line.strip())
        if match is None:
            continue
        name, raw_value = match.groups()
        values[name] = values.get(name, 0.0) + float(raw_value)

    def gauge(name: str) -> int | None:
        return int(values[name]) if name in values else None

    return {
        "process_resident_memory_bytes": gauge("process_resident_memory_bytes"),
        "http_inflight_requests": gauge("http_inflight_requests"),
        "database_query_count": gauge("db_query_duration_seconds_count"),
        "database_slow_query_count": gauge("db_slow_queries_total"),
        "database_connections": database_connections,
    }


async def database_connection_counts() -> dict[str, int]:
    """按数据库与后台进程汇总当前连接；只读，不改连接池。"""

    from app.database import SessionFactory

    async with SessionFactory() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT COALESCE(datname, '<background>') AS name, "
                    "COUNT(*) AS connections FROM pg_stat_activity GROUP BY datname ORDER BY name"
                )
            )
        ).mappings()
        return {str(row["name"]): int(row["connections"]) for row in rows.all()}


async def default_metrics_fetcher(base_url: str) -> str:
    import httpx

    async with httpx.AsyncClient(timeout=5) as client:
        response = await client.get(f"{base_url.rstrip('/')}/metrics")
        response.raise_for_status()
        return response.text


async def build_resource_trend(
    *,
    samples: int,
    interval_seconds: float,
    base_url: str = "http://127.0.0.1:8000",
    metrics_fetcher: Callable[[], Awaitable[str]] | None = None,
    database_sampler: Callable[[], Awaitable[dict[str, int]]] | None = None,
) -> dict[str, Any]:
    """采样 N 次并输出每项的首末差值；调用方可注入 fetcher 做确定性测试。"""

    if samples < 1:
        raise ValueError("samples 至少为 1")
    fetcher = metrics_fetcher or (lambda: default_metrics_fetcher(base_url))
    sampler = database_sampler or database_connection_counts
    series: list[dict[str, Any]] = []
    started = time.time()
    for index in range(samples):
        metrics_text = await fetcher()
        series.append(
            {
                "sample": index + 1,
                "sampled_at": time.time(),
                **summarize_metrics(metrics_text, database_connections=await sampler()),
            }
        )
        if index + 1 < samples:
            await asyncio.sleep(max(0.0, interval_seconds))

    first, last = series[0], series[-1]
    trend = {
        f"{key}_delta": (last[key] - first[key])
        if isinstance(first.get(key), int) and isinstance(last.get(key), int)
        else None
        for key in (
            "process_resident_memory_bytes",
            "http_inflight_requests",
            "database_query_count",
            "database_slow_query_count",
        )
    }
    return {
        "suite": "stage1-resource-trend-v1",
        "created_at": started,
        "samples": len(series),
        "interval_seconds": interval_seconds,
        "series": series,
        "trend": trend,
        "database_memory_bytes": None,
        "worker_memory_bytes": None,
        "passed": len(series) == samples and all(item["database_connections"] for item in series),
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--interval-seconds", type=float, default=1.0)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--save", type=Path)
    parser.add_argument("--overwrite", action="store_true")
    return parser.parse_args()


async def _run(args: argparse.Namespace) -> int:
    report = await build_resource_trend(
        samples=args.samples,
        interval_seconds=args.interval_seconds,
        base_url=args.base_url,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.save:
        if args.save.exists() and not args.overwrite:
            raise FileExistsError(f"资源趋势证据已存在：{args.save}")
        args.save.parent.mkdir(parents=True, exist_ok=True)
        args.save.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"saved={args.save}")
    return 0 if report["passed"] else 1


def main() -> int:
    return asyncio.run(_run(_parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
