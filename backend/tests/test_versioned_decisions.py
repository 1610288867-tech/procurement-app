"""阶段 1/2 集成验收：条款版本锚定、实际状态口径、决策记录与只读重放。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select, text

from app.database import SessionFactory
from app.infrastructure.records.approval import ApprovalTaskRecord
from app.infrastructure.records.clause import ClauseRecord
from app.infrastructure.records.decision import DecisionRecord
from app.infrastructure.repositories.clause_repo import ClauseRepository
from tests.test_api_approvals import World, _submit
from tests.test_api_approvals import world as _approvals_world  # noqa: F401

pytestmark = pytest.mark.integration

PREFIX = "TDEC"


def _key(tag: str) -> str:
    return f"{PREFIX}-{tag}-{uuid.uuid4().hex[:8].upper()}"


async def _make_clause(
    *, key: str, version: int = 1, required_roles: list[str], confirm: bool = True
) -> ClauseRecord:
    async with SessionFactory() as session:
        repo = ClauseRepository(session)
        for _ in range(1, version):
            await repo.create_candidate(
                clause_key=key,
                source_quote=f"{key} 占位版本",
                requirement="占位",
                condition={"gte": ["amount_fen", 0]},
                required_roles=required_roles,
            )
        record = await repo.create_candidate(
            clause_key=key,
            source_quote=f"{key} 原文 v{version}",
            requirement=f"v{version} 要求",
            condition={"gte": ["amount_fen", 0]},
            required_roles=required_roles,
        )
        assert record.version == version
        if confirm:
            record = await repo.confirm(
                record.id,
                confirmed_by=await _any_user_id(),
                supersede_previous=False,
            )
        await session.commit()
        return record


async def _any_user_id() -> uuid.UUID:
    async with SessionFactory() as session:
        found = await session.scalar(select(ClauseRecord.confirmed_by).limit(1))
    if found is not None:
        return found
    async with SessionFactory() as session:
        from app.infrastructure.records.auth import UserRecord

        found = await session.scalar(select(UserRecord.id).limit(1))
    assert found is not None
    return found


async def _task_rows(request_id: str) -> list[Any]:
    async with SessionFactory() as session:
        rows = await session.execute(
            select(
                ApprovalTaskRecord.step_order,
                ApprovalTaskRecord.role,
                ApprovalTaskRecord.clause_key,
                ApprovalTaskRecord.clause_version,
                ApprovalTaskRecord.status,
            )
            .where(ApprovalTaskRecord.request_id == uuid.UUID(request_id))
            .order_by(ApprovalTaskRecord.step_order)
        )
        return [row._mapping for row in rows.all()]


async def _decision_row(request_id: str) -> dict[str, Any]:
    async with SessionFactory() as session:
        row = (
            await session.execute(
                text(
                    "select request_id, engine_version, policy_snapshot, "
                    "input_snapshot, clause_snapshots, output_chain "
                    "from decision_records where request_id = :request_id"
                ),
                {"request_id": request_id},
            )
        ).mappings().one_or_none()
    assert row is not None, "提交事务必须写入决策记录"
    return dict(row)


async def _snapshot_effects(request_id: str) -> dict[str, int]:
    async with SessionFactory() as session:
        request = await session.execute(
            text("select version, status from purchase_requests where id = :id"),
            {"id": request_id},
        )
        request_row = request.one()
        tasks = await session.scalar(
            select(text("count(*)")).select_from(ApprovalTaskRecord).where(
                ApprovalTaskRecord.request_id == uuid.UUID(request_id)
            )
        )
        budgets = await session.scalar(
            text(
                "select count(*) from budget_transactions where request_id = :id"
            ),
            {"id": request_id},
        )
        events = await session.scalar(
            text("select count(*) from request_events where request_id = :id"),
            {"id": request_id},
        )
    return {
        "request_version": int(request_row.version),
        "request_status": 1 if request_row.status == "IN_APPROVAL" else 0,
        "tasks": int(tasks or 0),
        "budget_transactions": int(budgets or 0),
        "events": int(events or 0),
    }


@pytest.fixture(name="world")
async def _world_fixture(_approvals_world: World) -> AsyncIterator[World]:  # noqa: F811
    yield _approvals_world


@pytest.fixture(autouse=True)
async def clean_versioned_data(world: World) -> AsyncIterator[None]:
    async with SessionFactory() as session:
        await session.execute(
            delete(DecisionRecord).where(
                DecisionRecord.request_id.in_(world.requests)
            )
        )
        await session.execute(
            delete(ClauseRecord).where(ClauseRecord.clause_key.like(f"{PREFIX}%"))
        )
        await session.commit()
    yield
    async with SessionFactory() as session:
        await session.execute(
            delete(DecisionRecord).where(
                DecisionRecord.request_id.in_(world.requests)
            )
        )
        await session.execute(
            delete(ClauseRecord).where(ClauseRecord.clause_key.like(f"{PREFIX}%"))
        )
        await session.commit()


async def test_stage1_anchors_historical_clause_version_and_ignores_pending_tasks(
    world: World, admin_client: AsyncClient
) -> None:
    clause_v1 = await _make_clause(
        key=_key("HISTORY"), required_roles=["DEPT_MANAGER"]
    )
    policy = {
        "steps": [
            {
                "order": 10,
                "role": "DEPT_MANAGER",
                "mode": "SINGLE",
                "when": {"gte": ["amount_fen", 0]},
                "clause_key": clause_v1.clause_key,
                "clause_version": clause_v1.version,
            },
            {
                "order": 20,
                "role": "DEPT_HEAD",
                "mode": "SINGLE",
                "when": {"gte": ["amount_fen", 100_000]},
            },
        ],
        "skip_when_framework_contract": False,
    }
    response = await admin_client.put(
        f"/api/v1/admin/categories/{world.category['id']}/approval-policy",
        json={"approval_policy": policy, "expected_version": 1},
    )
    assert response.status_code == 200, response.text

    # 第二级必须能建出来；先只让第一级真实执行，确认进行中不报假缺级。
    head_client, _head_account = await world.make(
        ["DEPT_HEAD"], uuid.UUID(world.department["id"])
    )
    submitted = await _submit(
        world.requester, world.category["id"], "版本锚定申请", 200_000
    )
    world.requests.append(uuid.UUID(submitted["id"]))
    rows = await _task_rows(submitted["id"])
    assert rows[0]["clause_version"] == 1

    # 第一级完成、第二级仍 PENDING（流 RUNNING）：2A.9 / #16 口径下不参与缺级统计。
    task_id = await session_scalar_task_id(submitted["id"], 10)
    approve = await world.manager.post(
        f"/api/v1/approvals/tasks/{task_id}/approve",
        json={"version": 1},
    )
    assert approve.status_code == 200, approve.text

    running_report = await admin_client.get("/api/v1/admin/policy/deviations")
    assert running_report.status_code == 200, running_report.text
    running_body = running_report.json()
    assert [
        row for row in running_body["rows"] if row["request_id"] == submitted["id"]
    ] == [], "进行中的流不能把未到级算成偏差"

    # 第二级也批准（流 FLOW_APPROVED）：此时纳入偏差评估；
    # 条款只要求 DEPT_MANAGER，实际多了 DEPT_HEAD，故记为 EXTRA（INFO）而非缺级。
    head_task_id = await session_scalar_task_id(submitted["id"], 20)
    head_approve = await head_client.post(
        f"/api/v1/approvals/tasks/{head_task_id}/approve",
        json={"version": 1},
    )
    assert head_approve.status_code == 200, head_approve.text

    report = await admin_client.get("/api/v1/admin/policy/deviations")
    assert report.status_code == 200, report.text
    body = report.json()
    mine = [row for row in body["rows"] if row["request_id"] == submitted["id"]]
    assert len(mine) == 1
    assert mine[0]["clause_version"] == 1
    assert mine[0]["kind"] == "EXTRA"
    assert body["actual_evaluated_requests"] >= 1
    assert body["unanchored_requests"] >= 0


async def session_scalar_task_id(request_id: str, step_order: int) -> str:
    async with SessionFactory() as session:
        return str(
            await session.scalar(
                select(ApprovalTaskRecord.id).where(
                    ApprovalTaskRecord.request_id == uuid.UUID(request_id),
                    ApprovalTaskRecord.step_order == step_order,
                )
            )
        )


async def test_stage1_deviation_uses_the_anchored_clause_not_current_clause(
    world: World, admin_client: AsyncClient
) -> None:
    clause_v1 = await _make_clause(
        key=_key("OLD"), required_roles=["DEPT_MANAGER"]
    )
    policy = {
        "steps": [
            {
                "order": 10,
                "role": "DEPT_MANAGER",
                "mode": "SINGLE",
                "when": {"gte": ["amount_fen", 0]},
                "clause_key": clause_v1.clause_key,
                "clause_version": clause_v1.version,
            }
        ],
        "skip_when_framework_contract": False,
    }
    patch = await admin_client.put(
        f"/api/v1/admin/categories/{world.category['id']}/approval-policy",
        json={"approval_policy": policy, "expected_version": 1},
    )
    assert patch.status_code == 200, patch.text
    submitted = await _submit(world.requester, world.category["id"], "旧版申请", 100_000)
    world.requests.append(uuid.UUID(submitted["id"]))
    task_id = await session_scalar_task_id(submitted["id"], 10)
    approve = await world.manager.post(
        f"/api/v1/approvals/tasks/{task_id}/approve",
        json={"version": 1},
    )
    assert approve.status_code == 200, approve.text

    # 提交后发布 v2；偏差报告不能拿 v2 的新要求重判历史。
    async with SessionFactory() as session:
        repo = ClauseRepository(session)
        candidate = await repo.create_candidate(
            clause_key=clause_v1.clause_key,
            source_quote="v2 原文",
            requirement="v2 要求",
            condition={"gte": ["amount_fen", 0]},
            required_roles=["DEPT_MANAGER", "FINANCE", "GM"],
        )
        await repo.confirm(candidate.id, confirmed_by=await _any_user_id())
        await session.commit()

    report = await admin_client.get("/api/v1/admin/policy/deviations")
    assert report.status_code == 200, report.text
    body = report.json()
    assert body["match_count"] >= 1, "历史申请必须按 v1 判定为一致"
    assert all(row["request_id"] != submitted["id"] for row in body["rows"]), (
        "不能拿 v2 的新要求把 v1 历史误报成缺级"
    )


async def test_stage2_records_and_replays_without_side_effects(
    world: World, admin_client: AsyncClient
) -> None:
    clause = await _make_clause(
        key=_key("REPLAY"), required_roles=["DEPT_MANAGER"]
    )
    policy = {
        "steps": [
            {
                "order": 10,
                "role": "DEPT_MANAGER",
                "mode": "SINGLE",
                "when": {"gte": ["amount_fen", 0]},
                "clause_key": clause.clause_key,
                "clause_version": clause.version,
            }
        ],
        "skip_when_framework_contract": False,
    }
    patch = await admin_client.put(
        f"/api/v1/admin/categories/{world.category['id']}/approval-policy",
        json={"approval_policy": policy, "expected_version": 1},
    )
    assert patch.status_code == 200, patch.text
    submitted = await _submit(world.requester, world.category["id"], "决策重放申请", 100_000)
    request_id = submitted["id"]
    world.requests.append(uuid.UUID(request_id))

    stored = await _decision_row(request_id)
    assert stored["engine_version"] == "approval-chain@1"
    assert stored["policy_snapshot"] == {**policy, "urgency_extra_step": None}
    assert stored["input_snapshot"]["amount_fen"] == 100_000
    assert stored["clause_snapshots"][0]["clause_key"] == clause.clause_key
    assert stored["clause_snapshots"][0]["required_roles"] == ["DEPT_MANAGER"]
    assert stored["output_chain"][0]["role"] == "DEPT_MANAGER"

    detail = await world.requester.get(f"/api/v1/requests/{request_id}/decision")
    assert detail.status_code == 200, detail.text
    assert detail.json()["engine_version"] == "approval-chain@1"
    assert detail.json()["planned_chain"][0]["role"] == "DEPT_MANAGER"

    before = await _snapshot_effects(request_id)
    # 改现行策略与条款，证明重放只读历史快照。
    changed = {
        **policy,
        "steps": [
            {
                **policy["steps"][0],
                "role": "FINANCE",
                "clause_key": None,
                "clause_version": None,
            }
        ],
    }
    changed_policy = await admin_client.put(
        f"/api/v1/admin/categories/{world.category['id']}/approval-policy",
        json={"approval_policy": changed, "expected_version": 2},
    )
    assert changed_policy.status_code == 200, changed_policy.text

    replay = await world.requester.post(f"/api/v1/requests/{request_id}/decision/replay")
    assert replay.status_code == 200, replay.text
    body = replay.json()
    assert body["compatible"] is True
    assert body["replayed"] is True
    assert body["matches_original"] is True
    assert body["replayed_chain"][0]["role"] == "DEPT_MANAGER"
    assert body["message"] == ""

    after = await _snapshot_effects(request_id)
    assert after == before, "决策重放必须零副作用"


async def test_stage2_incompatible_engine_is_view_only(
    world: World, admin_client: AsyncClient
) -> None:
    single_policy = {
        "steps": [
            {
                "order": 10,
                "role": "DEPT_MANAGER",
                "mode": "SINGLE",
                "when": {"gte": ["amount_fen", 0]},
            }
        ],
        "skip_when_framework_contract": False,
    }
    patched = await admin_client.put(
        f"/api/v1/admin/categories/{world.category['id']}/approval-policy",
        json={"approval_policy": single_policy, "expected_version": 1},
    )
    assert patched.status_code == 200, patched.text
    submitted = await _submit(world.requester, world.category["id"], "不兼容申请", 100_000)
    request_id = submitted["id"]
    world.requests.append(uuid.UUID(request_id))
    await _decision_row(request_id)

    async with SessionFactory() as session:
        await session.execute(
            text(
                "update decision_records set engine_version = 'future-engine@99' "
                "where request_id = :id"
            ),
            {"id": request_id},
        )
        await session.commit()

    response = await world.requester.post(
        f"/api/v1/requests/{request_id}/decision/replay"
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["compatible"] is False
    assert body["replayed"] is False
    assert body["matches_original"] is None
    assert "只能查看历史结果" in body["message"]


async def test_stage4_half_million_threshold_publish_keeps_history_replay(
    world: World, admin_client: AsyncClient
) -> None:
    """最终验收：100 万→50 万发布；历史重放不变，新申请走新版。"""
    await world.make(["DEPT_HEAD"], uuid.UUID(world.department["id"]))
    current_policy = {
        "steps": [
            {
                "order": 10,
                "role": "DEPT_MANAGER",
                "mode": "SINGLE",
                "when": {"gte": ["amount_fen", 0]},
            },
            {
                "order": 20,
                "role": "DEPT_HEAD",
                "mode": "SINGLE",
                "when": {"gte": ["amount_fen", 1_000_000]},
            },
        ]
    }
    category_before = await admin_client.get(f"/api/v1/categories/{world.category['id']}")
    assert category_before.status_code == 200
    assert category_before.json()["version"] == 1
    candidate_policy = {
        "steps": [
            {
                "order": 10,
                "role": "DEPT_MANAGER",
                "mode": "SINGLE",
                "when": {"gte": ["amount_fen", 0]},
            },
            {
                "order": 20,
                "role": "DEPT_HEAD",
                "mode": "SINGLE",
                "when": {"gte": ["amount_fen", 500_000]},
            },
        ]
    }

    # 先把现行版固定为 100 万门槛；历史提交在 50 万处应只有部门主管。
    current = await admin_client.put(
        f"/api/v1/admin/categories/{world.category['id']}/approval-policy",
        json={"approval_policy": current_policy, "expected_version": 1},
    )
    assert current.status_code == 200, current.text
    historical = await _submit(
        world.requester, world.category["id"], "门槛发布前", 500_000
    )
    world.requests.append(uuid.UUID(historical["id"]))
    assert [row["role"] for row in await _task_rows(historical["id"])] == ["DEPT_MANAGER"]
    historical_decision = await _decision_row(historical["id"])
    snapshot = historical_decision["policy_snapshot"]
    assert [step["role"] for step in snapshot["steps"]] == ["DEPT_MANAGER", "DEPT_HEAD"]
    assert [step["when"]["gte"][1] for step in snapshot["steps"]] == [0, 1_000_000]

    # 发布前模拟：50 万边界上候选版新增负责人；确认后才发布。
    simulated = await admin_client.post(
        f"/api/v1/admin/categories/{world.category['id']}/approval-policy/simulate",
        json={"approval_policy": candidate_policy},
    )
    assert simulated.status_code == 200, simulated.text
    simulation = simulated.json()
    assert simulation["issues"] == []
    assert any(
        change["kind"] == "CONDITION_CHANGED" and change["role"] == "DEPT_HEAD"
        for change in simulation["changes"]
    )
    boundary = next(
        item
        for item in simulation["scenario_results"]
        if item["scenario"]["key"] == "normal@500000"
    )
    assert [step["role"] for step in boundary["current_chain"]] == ["DEPT_MANAGER"]
    assert [step["role"] for step in boundary["candidate_chain"]] == [
        "DEPT_MANAGER",
        "DEPT_HEAD",
    ]

    published = await admin_client.put(
        f"/api/v1/admin/categories/{world.category['id']}/approval-policy",
        json={"approval_policy": candidate_policy, "expected_version": 2},
    )
    assert published.status_code == 200, published.text
    assert published.json()["version"] == 3

    new_request = await _submit(
        world.requester, world.category["id"], "门槛发布后", 500_000
    )
    world.requests.append(uuid.UUID(new_request["id"]))
    assert [row["role"] for row in await _task_rows(new_request["id"])] == [
        "DEPT_MANAGER",
        "DEPT_HEAD",
    ]

    before_replay = await _snapshot_effects(historical["id"])
    replay = await world.requester.post(
        f"/api/v1/requests/{historical['id']}/decision/replay"
    )
    assert replay.status_code == 200, replay.text
    body = replay.json()
    assert body["compatible"] is True
    assert body["replayed"] is True
    assert body["matches_original"] is True
    assert [step["role"] for step in body["replayed_chain"]] == ["DEPT_MANAGER"]
    assert await _snapshot_effects(historical["id"]) == before_replay
