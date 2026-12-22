"""全链路跟踪 API 验收（2026-12-02 阶段二.4）。

五条场景：正常（已审批进行中）、预算不足（DRAFT 阻塞展示）、
发票异常（作废 → 异常阻塞）、已完成（PAID → 整体已完成）、越权（范围外 404）。
只读接口：不新增写入流程；直接插表只造展示数据，teardown 自己清。
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from app.database import SessionFactory

pytestmark = pytest.mark.integration


async def _create_submitted(rejection_world) -> str:
    response = await rejection_world.requester.post(
        '/api/v1/requests',
        json={'category_id': rejection_world.category_id, 'title': '全链路跟踪用例'},
    )
    assert response.status_code == 201, response.text
    request_id = response.json()['id']
    version = response.json()['version']
    replace = await rejection_world.requester.put(
        f'/api/v1/requests/{request_id}/items',
        json={'version': version, 'items': [{'name': '跟踪物料', 'quantity': 2, 'unit': '台', 'unit_price_fen': 120_000}]},
    )
    assert replace.status_code == 200, replace.text
    submit = await rejection_world.requester.post(
        f'/api/v1/requests/{request_id}/submit',
        headers={'Idempotency-Key': f'track-{uuid.uuid4()}'},
        json={'version': 2},
    )
    assert submit.status_code == 200, submit.text
    return request_id


async def test_tracking_normal_flow(rejection_world) -> None:
    request_id = await _create_submitted(rejection_world)
    response = await rejection_world.requester.get(f'/api/v1/requests/{request_id}/tracking')
    assert response.status_code == 200, response.text
    body = response.json()
    keys = [s['key'] for s in body['stages']]
    assert keys[0] == 'overall' and 'approval' in keys
    approval = next(s for s in body['stages'] if s['key'] == 'approval')
    assert approval['state'] in ('等待他人', '进行中')
    assert body['match']['order_amount_fen'] is None


async def test_tracking_budget_blocked_draft(rejection_world) -> None:
    request_id = await _create_submitted(rejection_world)
    response = await rejection_world.requester.get(f'/api/v1/requests/{request_id}/tracking')
    body = response.json()
    overall = body['stages'][0]
    assert overall['key'] == 'overall'
    # 口径①（2026-12-21 拍板）：申请人**看不到**预算流水（旧断言"申请人可见
    # 预算流水"与收口口径相反，已翻转）；商业角色照常可见。
    assert body['budget_transactions'] == []
    finance_body = (
        await rejection_world.finance.get(f'/api/v1/requests/{request_id}/tracking')
    ).json()
    assert any(t['kind'] == 'RESERVE' for t in finance_body['budget_transactions']), (
        '财务仍应看到提交时的 RESERVE 流水'
    )


async def test_tracking_hides_losing_quotes_from_requester(rejection_world) -> None:
    """口径①：申请人的跟踪里只有**成交**那一行报价；商业角色看全部。"""
    request_id = await _create_submitted(rejection_world)
    inserted: list[str] = []
    async with SessionFactory() as session:
        requester_id = await session.scalar(
            text('select requester_id from purchase_requests where id = :rid'),
            {'rid': request_id},
        )
        for idx, status in enumerate(('SUBMITTED', 'SELECTED')):
            supplier_id = str(uuid.uuid4())
            quotation_id = str(uuid.uuid4())
            await session.execute(
                text(
                    "insert into suppliers (id, name, code, active) "
                    "values (:id, :name, :code, true)"
                ),
                {'id': supplier_id, 'name': f'跟中供{idx}', 'code': f'TRK-{idx}-{uuid.uuid4().hex[:6]}'},
            )
            inserted.append(supplier_id)
            await session.execute(
                text(
                    "insert into quotations (id, request_id, supplier_id, amount, "
                    "currency, status, created_by) "
                    "values (:id, :rid, :sid, :amt, 'CNY', :st, :by)"
                ),
                {
                    'id': quotation_id,
                    'rid': request_id,
                    'sid': supplier_id,
                    'amt': 240_000 - idx,
                    'st': status,
                    'by': requester_id,
                },
            )
            inserted.append(quotation_id)
        await session.commit()
    try:
        body = (
            await rejection_world.requester.get(f'/api/v1/requests/{request_id}/tracking')
        ).json()
        assert [q['status'] for q in body['quotations']] == ['SELECTED'], (
            '申请人只该看到成交（SELECTED）那一行'
        )
        finance_body = (
            await rejection_world.finance.get(f'/api/v1/requests/{request_id}/tracking')
        ).json()
        assert sorted(q['status'] for q in finance_body['quotations']) == [
            'SELECTED',
            'SUBMITTED',
        ], '财务看全部报价'
    finally:
        async with SessionFactory() as session:
            for quotation_id in inserted[1:]:
                await session.execute(
                    text('delete from quotations where id = :id'), {'id': quotation_id}
                )
            for supplier_id in inserted[::2]:
                await session.execute(
                    text('delete from suppliers where id = :id'), {'id': supplier_id}
                )
            await session.commit()


async def test_tracking_invoice_voided_shows_blocked(rejection_world) -> None:
    """作废票的口径（2026-12-21 修正）：

    - 金额只算**有效**发票：旧实现对全部发票求和，这里 VOIDED 240_000 会被
      错算成"发票与订单一致"；修正后 active 合计为 0，与订单不一致 → 断言翻转。
    - 阶段阻塞判据 = "作废后没有有效票顶上"：只有作废票 → 阻塞；
      作废 + 有效并存 → 不阻塞（重开后应恢复正常），金额只算有效那张。
    """
    request_id = await _create_submitted(rejection_world)
    inserted: list[str] = []
    async with SessionFactory() as session:
        supplier_id = (await session.scalar(text('select id from suppliers order by created_at limit 1')))
        assert supplier_id is not None, '种子供应商缺失'
        order_id = str(uuid.uuid4())
        await session.execute(text("insert into purchase_orders (id, request_id, supplier_id, order_no, amount, status, created_by) values (:id, :rid, :sid, :ono, :amt, 'ORDERED', :by)"), {'id': order_id, 'rid': request_id, 'sid': supplier_id, 'ono': 'PO-T1', 'amt': 240_000, 'by': rejection_world.requester_account.id})
        inserted.append(order_id)
        invoice_id = str(uuid.uuid4())
        await session.execute(text("insert into invoices (id, request_id, supplier_id, invoice_no, status, amount, tax_amount, created_by) values (:id, :rid, :sid, :ino, 'VOIDED', :amt, 0, :by)"), {'id': invoice_id, 'rid': request_id, 'sid': supplier_id, 'ino': 'INV-T1', 'amt': 240_000, 'by': rejection_world.requester_account.id})
        inserted.append(invoice_id)
        await session.commit()
    try:
        response = await rejection_world.manager.get(f'/api/v1/requests/{request_id}/tracking')
        assert response.status_code == 200, response.text
        body = response.json()
        invoice_stage = next(s for s in body['stages'] if s['key'] == 'invoice')
        assert invoice_stage['state'] == '异常阻塞'
        # 只有作废票：有效发票合计 0 ≠ 订单 240_000（旧实现错算成 True）
        assert body['match']['invoice_matches_order'] is False
        assert body['match']['invoice_amount_fen'] == 0

        # 重开有效票后：阻塞清除，金额只算有效那张
        active_id = str(uuid.uuid4())
        async with SessionFactory() as session:
            await session.execute(text("insert into invoices (id, request_id, supplier_id, invoice_no, status, amount, tax_amount, created_by) values (:id, :rid, :sid, :ino, 'ACTIVE', :amt, 0, :by)"), {'id': active_id, 'rid': request_id, 'sid': supplier_id, 'ino': 'INV-T2', 'amt': 240_000, 'by': rejection_world.requester_account.id})
            inserted.append(active_id)
            await session.commit()
        response = await rejection_world.manager.get(f'/api/v1/requests/{request_id}/tracking')
        assert response.status_code == 200, response.text
        body = response.json()
        invoice_stage = next(s for s in body['stages'] if s['key'] == 'invoice')
        assert invoice_stage['state'] == '已完成'
        assert body['match']['invoice_matches_order'] is True
        assert body['match']['invoice_amount_fen'] == 240_000
    finally:
        async with SessionFactory() as session:
            for row_id in inserted[1:]:
                await session.execute(text('delete from invoices where id = :id'), {'id': row_id})
            await session.execute(text('delete from purchase_orders where id = :id'), {'id': inserted[0]})
            await session.commit()


async def test_tracking_completed_paid(rejection_world) -> None:
    request_id = await _create_submitted(rejection_world)
    inserted: list[str] = []
    async with SessionFactory() as session:
        await session.execute(text("update purchase_requests set status = 'PAID' where id = :rid"), {'rid': request_id})
        await session.execute(text("update approval_flows set status = 'APPROVED', completed_at = now() where request_id = :rid"), {'rid': request_id})
        await session.execute(text("update approval_tasks set status = 'APPROVED', decided_at = now() where request_id = :rid"), {'rid': request_id})
        supplier_id = (await session.scalar(text('select id from suppliers order by created_at limit 1')))
        assert supplier_id is not None, '种子供应商缺失'
        order_id = str(uuid.uuid4())
        await session.execute(text("insert into purchase_orders (id, request_id, supplier_id, order_no, amount, status, created_by) values (:id, :rid, :sid, :ono, :amt, 'RECEIVED', :by)"), {'id': order_id, 'rid': request_id, 'sid': supplier_id, 'ono': 'PO-T2', 'amt': 240_000, 'by': rejection_world.requester_account.id})
        inserted.append(order_id)
        payment_id = str(uuid.uuid4())
        await session.execute(text("insert into payments (id, request_id, amount, status, attempt_no, created_by) values (:id, :rid, :amt, 'PAID', 1, :by)"), {'id': payment_id, 'rid': request_id, 'amt': 240_000, 'by': rejection_world.requester_account.id})
        inserted.append(payment_id)
        await session.commit()
    try:
        response = await rejection_world.requester.get(f'/api/v1/requests/{request_id}/tracking')
        assert response.status_code == 200, response.text
        overall = response.json()['stages'][0]
        assert overall['state'] == '已完成'
    finally:
        async with SessionFactory() as session:
            await session.execute(text('delete from payments where id = :id'), {'id': inserted[1]})
            await session.execute(text('delete from purchase_orders where id = :id'), {'id': inserted[0]})
            await session.commit()


async def test_tracking_out_of_scope_is_404(rejection_world) -> None:
    request_id = await _create_submitted(rejection_world)
    other_client, _ = await rejection_world.make_no_dept(['REQUESTER'])
    response = await other_client.get(f'/api/v1/requests/{request_id}/tracking')
    assert response.status_code == 404


async def test_timeline_hides_quote_details_from_requester(rejection_world) -> None:
    """口径①：申请详情时间线对申请人剔除各家报价、裁掉定标理由与各家有效报价。

    申请详情、独立 timeline 端点与 Agent 工具（get_purchase_request*）都经
    `get_request_detail` 走同一份过滤 —— 这里钉住 HTTP 出口的行为。
    """
    request_id = await _create_submitted(rejection_world)
    inserted = False
    async with SessionFactory() as session:
        requester_id = await session.scalar(
            text('select requester_id from purchase_requests where id = :rid'),
            {'rid': request_id},
        )
        await session.execute(
            text(
                "insert into request_events (id, request_id, event_type, from_status, "
                "to_status, actor_id, payload) values (:id, :rid, 'QUOTATION_ADDED', "
                "'SOURCING', 'SOURCING', :by, :payload1), (:id2, :rid, "
                "'QUOTATION_AWARDED', 'SOURCING', 'AWARDED', :by, :payload2)"
            ),
            {
                'id': str(uuid.uuid4()),
                'id2': str(uuid.uuid4()),
                'rid': request_id,
                'by': requester_id,
                'payload1': '{"supplier_name": "同行甲", "amount_fen": 230000}',
                'payload2': (
                    '{"supplier_name": "中标乙", "deal_unit_price_fen": 120000, '
                    '"selection_reason": "价格最低", '
                    '"effective_quotes": [{"supplier_name": "同行甲", "amount_fen": 230000}]}'
                ),
            },
        )
        await session.commit()
        inserted = True

    assert inserted
    try:
        detail = (
            await rejection_world.requester.get(f'/api/v1/requests/{request_id}')
        ).json()
        award_events = [
            e for e in detail['timeline'] if e['event_type'] == 'QUOTATION_AWARDED'
        ]
        assert award_events, '定标事件保留（成交供应商与成交价可见）'
        payload = award_events[0]['payload']
        assert payload['supplier_name'] == '中标乙'
        assert payload['deal_unit_price_fen'] == 120_000
        assert 'selection_reason' not in payload, '定标理由对申请人不可见'
        assert 'effective_quotes' not in payload, '各家有效报价对申请人不可见'
        assert not [
            e for e in detail['timeline'] if e['event_type'] == 'QUOTATION_ADDED'
        ], '各家报价登记事件整条剔除'

        finance_detail = (
            await rejection_world.finance.get(f'/api/v1/requests/{request_id}')
        ).json()
        finance_award = next(
            e
            for e in finance_detail['timeline']
            if e['event_type'] == 'QUOTATION_AWARDED'
        )
        assert finance_award['payload']['selection_reason'] == '价格最低'
        assert finance_award['payload']['effective_quotes']
    finally:
        async with SessionFactory() as session:
            await session.execute(
                text(
                    "delete from request_events where request_id = :rid "
                    "and event_type in ('QUOTATION_ADDED', 'QUOTATION_AWARDED')"
                ),
                {'rid': request_id},
            )
            await session.commit()
