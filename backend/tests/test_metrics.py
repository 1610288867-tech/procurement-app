"""指标的口径与接线（阶段 2）。

分两档：
- **纯函数**（路由归并、语句归类、慢查询告警）用单测钉住 —— 它们错了不会报错，
  只会让时间序列悄悄变多/变少，或者让"慢"这件事没人知道。
- **接线**（`/metrics` 真能吐出数、慢查询真会 +1）用集成测试，因为那部分
  依赖真实请求与真实数据库。
"""

from __future__ import annotations

import logging
import re
from types import SimpleNamespace

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from app.database import SessionFactory
from app.infrastructure import metrics


def _value(body: str, series: str) -> float:
    """从 /metrics 文本里取一条序列的值；没有这条序列算 0。"""
    match = re.search(rf"^{re.escape(series)}\s+([0-9.eE+-]+)$", body, re.MULTILINE)
    return float(match.group(1)) if match else 0.0


@pytest.mark.unit
def test_route_template_uses_pattern_not_raw_path() -> None:
    scope = {"route": SimpleNamespace(path="/api/v1/requests/{request_id}")}
    assert metrics.route_template(scope, "/api/v1/requests/8f3c") == "/api/v1/requests/{request_id}"


@pytest.mark.unit
def test_unmatched_path_is_one_bucket_not_many() -> None:
    # 404 / 爬虫乱打：没有路由模板，全部归到一个桶里。
    assert metrics.route_template({}, "/nope/8f3c") == "<unmatched>"
    assert metrics.route_template({"route": None}, "/another") == "<unmatched>"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        ("SELECT 1", "select"),
        ("  insert into t values (1)", "insert"),
        ("UPDATE t SET a=1", "update"),
        ("delete from t", "delete"),
        ("WITH x AS (SELECT 1) SELECT * FROM x", "with"),
        ("VACUUM", "other"),
        ("", "other"),
    ],
)
def test_statement_kind_is_first_word(statement: str, expected: str) -> None:
    assert metrics.statement_kind(statement) == expected


@pytest.mark.unit
def test_slow_query_warns_with_request_id(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="procurement.metrics")
    metrics.set_request_id("abc123def456")
    metrics.observe_db(operation="select", seconds=metrics.SLOW_QUERY_SECONDS + 0.1)
    messages = [record.getMessage() for record in caplog.records]
    assert any("db slow query" in m and "request_id=abc123def456" in m for m in messages)


@pytest.mark.unit
def test_fast_query_does_not_warn(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="procurement.metrics")
    metrics.observe_db(operation="select", seconds=0.001)
    assert not [record for record in caplog.records if "db slow query" in record.getMessage()]


# ---------- 接线（真请求 / 真数据库） ----------


@pytest.mark.integration
async def test_metrics_endpoint_reports_http_and_build_info(client: AsyncClient) -> None:
    await client.get("/health/live")
    response = await client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    body = response.text
    assert 'http_requests_total{method="GET",route="/health/live",status="200"}' in body
    assert 'app_info{version="0.1.0"}' in body


@pytest.mark.integration
async def test_slow_db_statement_increments_counter(client: AsyncClient) -> None:
    before = _value((await client.get("/metrics")).text, 'db_slow_queries_total{operation="select"}')

    async with SessionFactory() as session:
        await session.execute(text("select pg_sleep(0.6)"))

    after = _value((await client.get("/metrics")).text, 'db_slow_queries_total{operation="select"}')
    # 进程内全局计数器：只能断言"变多了"，不能断言"恰好 =1"
    # （其它用例也可能留下过慢查询）。
    assert after > before


@pytest.mark.integration
async def test_unmatched_requests_are_counted_once(client: AsyncClient) -> None:
    await client.get("/definitely-not-a-route")
    body = (await client.get("/metrics")).text
    assert 'route="<unmatched>",status="404"' in body
