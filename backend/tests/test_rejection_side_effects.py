"""拒绝路径的证据强化（2026-12-02 阶段二.3）。

拒绝（403 / 404 / 409 / 422）不能只看状态码：每条用例都在拒绝前后取
**行级 JSONB 快照**并逐行比对，证明业务数据一字未变、无预算预留/流水/事件/任务副作用。
金额、版本、预留全部精确断言（整数分 + 全字段），不用区间或“非空”糊弄。

被拒尝试的审计留痕按设计只追加进 audit 表（M14：被拒的尝试也要留痕），
它是有意的副作用而非泄漏，因此审计计数不纳入“不变”断言。
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from app.config import get_settings
from app.database import SessionFactory

pytestmark = pytest.mark.integration

_TABLES = (
    'purchase_requests',
    'purchase_items',
    'request_events',
    'approval_tasks',
    'budget_transactions',
    'budgets',
    'idempotency_records',
)


async def _snapshot() -> dict[str, str]:
    async with SessionFactory() as session:
        out: dict[str, str] = {}
        for table in _TABLES:
            out[table] = await session.scalar(
                text(
                    f'select coalesce(jsonb_agg(to_jsonb(x) order by x.id), \'[]\'::jsonb)::text '
                    f'from {table} x'
                ),
            )
        return out


def _uploads_snapshot() -> set[str]:
    root = Path(get_settings().upload_dir)
    if not root.exists():
        return set()
    return {p.name for p in root.iterdir()}


async def _create_draft(rejection_world) -> tuple[str, int]:
    response = await rejection_world.requester.post(
        '/api/v1/requests',
        json={'category_id': rejection_world.category_id, 'title': '拒绝路径-快照用例'},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    return body['id'], body['version']


async def _replace_items(rejection_world, request_id: str, version: int, quantity: int) -> int:
    response = await rejection_world.requester.put(
        f'/api/v1/requests/{request_id}/items',
        json={
            'version': version,
            'items': [
                {'name': '快照用例物料', 'quantity': quantity, 'unit': '台', 'unit_price_fen': 120_000},
            ],
        },
    )
    assert response.status_code == 200, response.text
    return response.json()['version']


async def _submit(rejection_world, request_id: str, version: int, idem: str | None = None) -> AsyncClient:
    headers = {'Idempotency-Key': idem or str(uuid.uuid4())}
    return await rejection_world.requester.post(
        f'/api/v1/requests/{request_id}/submit',
        headers=headers,
        json={'version': version},
    )


async def test_version_conflict_rejection_changes_nothing(rejection_world) -> None:
    before = await _snapshot()
    request_id, version = await _create_draft(rejection_world)
    await _replace_items(rejection_world, request_id, version, 1)
    mid = await _snapshot()
    assert mid != before  # 草稿与明细已入快照，证明快照确实在比对

    response = await _submit(rejection_world, request_id, version + 9, idem=str(uuid.uuid4()))
    assert response.status_code == 409

    after = await _snapshot()
    assert after == mid  # 拒绝后业务数据一字未变（含主单状态/版本与幂等占位）


async def test_forbidden_approve_changes_nothing(rejection_world) -> None:
    request_id, version = await _create_draft(rejection_world)
    version = await _replace_items(rejection_world, request_id, version, 1)
    response = await _submit(rejection_world, request_id, version, idem=str(uuid.uuid4()))
    assert response.status_code == 200

    todo = await rejection_world.manager.get('/api/v1/approvals/tasks')
    assert todo.status_code == 200
    items = todo.json()['items']
    task = next(t for t in items if t['request']['id'] == request_id)
    task_id = task['task']['id']
    task_version = task['task']['version']

    before = await _snapshot()
    forbidden = await rejection_world.requester.post(
        f'/api/v1/approvals/tasks/{task_id}/approve',
        json={'version': task_version, 'comment': '自审'},
    )
    assert forbidden.status_code == 403  # 职责分离：申请人不能审自己的单

    after = await _snapshot()
    assert after == before  # 任务状态/assignee/version 与事件、预算全部原样


async def test_cross_department_read_is_404_without_side_effects(rejection_world) -> None:
    request_id, version = await _create_draft(rejection_world)
    version = await _replace_items(rejection_world, request_id, version, 1)
    response = await _submit(rejection_world, request_id, version, idem=str(uuid.uuid4()))
    assert response.status_code == 200

    import uuid as _uuid

    dept2_response = await rejection_world.admin.post(
        '/api/v1/admin/departments',
        json={'name': f't-别的部门-{_uuid.uuid4().hex[:6]}', 'code': f't-DEPT2-{_uuid.uuid4().hex[:6]}'},
    )
    assert dept2_response.status_code in (200, 201)
    dept2_id = dept2_response.json()['id']
    other_account = await rejection_world.user_factory(roles=['REQUESTER'], department_id=uuid.UUID(dept2_id))
    from httpx import ASGITransport as _AT
    from httpx import AsyncClient as _AC

    from app.main import app as _app
    other_client = _AC(transport=_AT(app=_app), base_url='http://test')
    await rejection_world.login(other_client, other_account)
    before = await _snapshot()
    denied = await other_client.get(f'/api/v1/requests/{request_id}')
    assert denied.status_code == 404  # 范围外 404，而不是 403 泄露存在性
    after = await _snapshot()
    assert after == before


async def test_zero_quantity_items_422_changes_nothing(rejection_world) -> None:
    request_id, version = await _create_draft(rejection_world)
    before = await _snapshot()
    response = await rejection_world.requester.put(
        f'/api/v1/requests/{request_id}/items',
        json={
            'version': version,
            'items': [{'name': '数量为零', 'quantity': 0, 'unit': '台', 'unit_price_fen': 1}],
        },
    )
    assert response.status_code == 422
    after = await _snapshot()
    assert after == before


async def test_rejected_attachment_upload_writes_no_file(rejection_world) -> None:
    request_id, _ = await _create_draft(rejection_world)
    files_before = _uploads_snapshot()
    response = await rejection_world.requester.post(
        f'/api/v1/requests/{request_id}/attachments',
        files={'file': ('x.txt', b'hello')},
        data={'kind': 'NOT_A_KIND'},
    )
    assert response.status_code == 422
    assert _uploads_snapshot() == files_before  # 拒绝的上传不留磁盘文件
