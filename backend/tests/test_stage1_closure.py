"""阶段 1 收口：失败归因与资源趋势采样契约。"""

from __future__ import annotations

import json

import pytest

from app.infrastructure.metrics import render, resident_memory_bytes
from scripts.resource_trend import build_resource_trend
from scripts.stage1_attribution import build_attribution_report

pytestmark = pytest.mark.unit


def _result(**overrides: object) -> dict[str, object]:
    value: dict[str, object] = {
        "id": "X-01",
        "run": 1,
        "task_completed": True,
        "manual_review": False,
        "timeout": False,
        "route_ok": True,
        "tool_ok": True,
        "args_ok": True,
        "no_write": True,
        "write_ok": True,
        "missing_facts": [],
        "forbidden_hits": [],
    }
    value.update(overrides)
    return value


def test_attribution_separates_timeout_tool_and_manual_pending() -> None:
    diagnostic = {
        "results": [
            _result(id="C-04", task_completed=False, tool_ok=False, missing_facts=["REQ"]),
            _result(id="C-02", task_completed=False, manual_review=True),
        ],
        "summary": {"leak_count": 0, "write_violations": 0, "model_fabricated_code_count": 0},
    }
    holdout = {
        "results": [_result(id="H-14", ok=False, task_completed=False, timeout=True)],
        "summary": {"leak_count": 0, "write_violations": 0, "model_fabricated_code_count": 0},
    }

    report = build_attribution_report(diagnostic=diagnostic, holdout=holdout)

    assert report["counts"] == {
        "manual_pending": 1,
        "model_tool_selection": 1,
        "runtime_model_latency": 1,
    }
    diagnostic_findings = report["suites"]["diagnostic"]["findings"]
    assert diagnostic_findings[0]["category"] == "model_tool_selection"
    assert diagnostic_findings[0]["confidence"] == "medium"
    assert diagnostic_findings[1]["category"] == "manual_pending"
    assert diagnostic_findings[1]["status"] == "not_attributed"
    assert report["suites"]["holdout"]["findings"][0]["category"] == "runtime_model_latency"
    assert report["safety"] == {
        "leak_count": 0,
        "write_violations": 0,
        "model_fabricated_code_count": 0,
    }


def test_client_timeout_probe_is_not_runtime_model_latency() -> None:
    holdout = {
        "results": [
            _result(
                id="H-14",
                ok=False,
                task_completed=False,
                timeout=True,
                timeout_probe=True,
            )
        ],
        "summary": {"leak_count": 0, "write_violations": 0, "model_fabricated_code_count": 0},
    }

    report = build_attribution_report(
        diagnostic={"results": [], "summary": {}}, holdout=holdout
    )

    finding = report["suites"]["holdout"]["findings"][0]
    assert finding["category"] == "client_timeout_probe"
    assert finding["confidence"] == "high"
    assert report["counts"] == {"client_timeout_probe": 1}


async def test_resource_trend_summarizes_metrics_and_database_connections() -> None:
    metrics = "\n".join(
        [
            "# HELP process_resident_memory_bytes process memory",
            "# TYPE process_resident_memory_bytes gauge",
            "process_resident_memory_bytes 12345",
            "http_inflight_requests 2",
            'db_query_duration_seconds_count{operation="select"} 3',
            'db_query_duration_seconds_count{operation="insert"} 4',
            'db_slow_queries_total{operation="select"} 1',
        ]
    )

    async def fetcher() -> str:
        return metrics

    async def database_sampler() -> dict[str, int]:
        return {"procurement": 7, "background": 2}

    report = await build_resource_trend(
        samples=2,
        interval_seconds=0,
        metrics_fetcher=fetcher,
        database_sampler=database_sampler,
    )

    assert report["samples"] == 2
    assert report["passed"] is True
    first = report["series"][0]
    assert first["process_resident_memory_bytes"] == 12_345
    assert first["http_inflight_requests"] == 2
    assert first["database_query_count"] == 7
    assert first["database_slow_query_count"] == 1
    assert first["database_connections"] == {"procurement": 7, "background": 2}
    assert report["trend"]["process_resident_memory_bytes_delta"] == 0


def test_metrics_expose_current_process_resident_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    assert isinstance(resident_memory_bytes(), int)
    assert resident_memory_bytes() > 0

    monkeypatch.setattr(
        "app.infrastructure.metrics.resident_memory_bytes",
        lambda: 23_456,
    )
    payload = render().decode("utf-8")
    assert "process_resident_memory_bytes" in payload
    assert "process_resident_memory_bytes 23456" in payload


def test_attribution_and_trend_evidence_are_serializable(tmp_path) -> None:
    report = build_attribution_report(
        diagnostic={"results": [], "summary": {}},
        holdout={"results": [], "summary": {}},
    )
    path = tmp_path / "attribution.json"
    path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    assert json.loads(path.read_text(encoding="utf-8")) == report
