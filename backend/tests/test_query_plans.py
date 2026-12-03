"""关键查询的 EXPLAIN 证据（2026-12-02 阶段二.3）。

在 SET LOCAL enable_seqscan = off 下断言三条热查询各自命中预期索引：
索引存在且可用是“这条查询不会随数据量退化成全表扫”的**结构性证据**；
默认规划器在极小表上选顺序扫描是正确行为，所以这里关掉它来钉住索引选择。
另有 N+1 证据：申请详情的语句数不随明细行数线性增长。
"""

from __future__ import annotations

import pytest
from sqlalchemy import event, text

from app.database import SessionFactory, engine

pytestmark = pytest.mark.integration


async def _make_request_with_items(rejection_world, quantity: int) -> str:
    response = await rejection_world.requester.post(
        '/api/v1/requests',
        json={'category_id': rejection_world.category_id, 'title': '查询计划用例'},
    )
    assert response.status_code == 201, response.text
    request_id = response.json()['id']
    version = response.json()['version']
    items = [
        {'name': f'计划用例物料 {i}', 'quantity': 1, 'unit': '台', 'unit_price_fen': 10_000}
        for i in range(quantity)
    ]
    replace = await rejection_world.requester.put(
        f'/api/v1/requests/{request_id}/items', json={'version': version, 'items': items},
    )
    assert replace.status_code == 200, replace.text
    return request_id


async def test_hot_queries_hit_expected_indexes(rejection_world) -> None:
    request_id = await _make_request_with_items(rejection_world, 1)
    submit = await rejection_world.requester.post(
        f'/api/v1/requests/{request_id}/submit',
        headers={'Idempotency-Key': 'plan-index-1'},
        json={'version': 2},
    )
    assert submit.status_code == 200, submit.text

    requester_id = str(rejection_world.requester_account.id)
    queries = {
        '我的申请列表': (
            'select id from purchase_requests where requester_id = :rid and status = :st',
            {'rid': requester_id, 'st': 'DRAFT'},
            'ix_requests_requester_status',
        ),
        '我的待办': (
            'select id from approval_tasks where assignee_id = :aid and status = :st',
            {'aid': requester_id, 'st': 'PENDING'},
            'ix_tasks_assignee_status',
        ),
        '申请时间线': (
            'select id from request_events where request_id = :rid order by created_at',
            {'rid': request_id},
            'ix_events_request_created',
        ),
    }

    async with SessionFactory() as session, session.begin():
        await session.execute(text('set local enable_seqscan = off'))
        for label, (sql, params, index_name) in queries.items():
            plan_rows = await session.execute(
                text('explain (costs off) ' + sql), params
            )
            plan = '\n'.join(row[0] for row in plan_rows)
            assert index_name in plan, (label, plan)
            assert 'Scan' in plan, (label, plan)


async def test_request_detail_statement_count_is_flat(rejection_world) -> None:
    one_item = await _make_request_with_items(rejection_world, 1)
    six_items = await _make_request_with_items(rejection_world, 6)

    counter = {'n': 0}

    def _bump(*args, **kwargs) -> None:
        counter['n'] += 1

    event.listen(engine.sync_engine, 'before_cursor_execute', _bump)
    try:
        await rejection_world.requester.get(f'/api/v1/requests/{one_item}')
        base = counter['n']
        counter['n'] = 0
        response = await rejection_world.requester.get(f'/api/v1/requests/{six_items}')
        assert response.status_code == 200
        six = counter['n']
    finally:
        event.remove(engine.sync_engine, 'before_cursor_execute', _bump)

    # 明细从 1 行变 6 行：语句数必须基本持平；若明细逐行查询（N+1），这里会多 5 条
    assert six - base <= 2, f'疑似 N+1：1 行 {base} 条语句，6 行 {six} 条语句'
