"""A′ 闭环的集成测试（M15）—— 需要 PostgreSQL。

逐条对着 M15 的验收标准写：

    15.1 `GET /admin/policy/coverage` 返回三类，且"不可机械核查"必须带原因
    15.3 提交时把策略步骤上的 `clause_key` 回填进 `approval_tasks`；没绑的保持 NULL
    15.4 偏差报告：缺级 = ALERT、多级 = INFO，一条用例同时覆盖两种判定
    15.5 `POST /admin/clauses/{id}/confirm`：确认成功，**重复确认 409**

15.1 的 `IMPLEMENTED` 档为什么由纯函数单测覆盖（见 `test_clause.py`）而不是这里：
接口的语义是"这条条款在**全部**现行策略上都成立"，
所以一条"已实现"的断言同时依赖库里所有品类的策略 —— 那样写出来的用例
会因为别人的种子数据而红或绿，测的是环境而不是代码。这里改为断言
"词表 + 不可核查带原因 + 缺口指到具体品类"这三件与状态无关的事实。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, func, select

from app.boundaries.http import policy as policy_boundary
from app.database import SessionFactory
from app.infrastructure.records.agent_run import AgentRunRecord
from app.infrastructure.records.approval import ApprovalFlowRecord, ApprovalTaskRecord
from app.infrastructure.records.auth import UserRecord
from app.infrastructure.records.clause import ClauseRecord
from app.infrastructure.records.knowledge import ChatMessageRecord, ChatSessionRecord
from app.infrastructure.records.purchase import RequestEventRecord
from app.infrastructure.repositories.clause_repo import ClauseRepository
from tests.test_api_approvals import World, _submit
from tests.test_api_approvals import world as _approvals_world  # noqa: F401

pytestmark = pytest.mark.integration

PREFIX = "TCL"


def _key(tag: str) -> str:
    return f"{PREFIX}-{tag}-{uuid.uuid4().hex[:8].upper()}"


async def _any_user_id() -> uuid.UUID:
    async with SessionFactory() as session:
        found = await session.scalar(select(UserRecord.id).limit(1))
    assert found is not None, "测试库里至少得有一个账号才能当确认人"
    return found


async def _make_clause(
    *,
    key: str,
    required_roles: list[str] | None = None,
    condition: dict[str, Any] | None = None,
    confirm: bool = True,
) -> ClauseRecord:
    """造一条条款。默认直接确认（未确认的候选不参与覆盖矩阵与偏差判定）。"""
    async with SessionFactory() as session:
        repo = ClauseRepository(session)
        record = await repo.create_candidate(
            clause_key=key,
            source_quote="测试用条款原文",
            requirement="测试用要求",
            condition=condition or {"gte": ["amount_fen", 0]},
            required_roles=required_roles or [],
        )
        if confirm:
            record = await repo.confirm(
                record.id, confirmed_by=await _any_user_id(), supersede_previous=False
            )
        await session.commit()
        return record


async def _tasks_of(request_id: str) -> list[Any]:
    """只读列，避开身份映射（同 `test_api_approvals._tasks_of` 的理由）。"""
    async with SessionFactory() as session:
        rows = await session.execute(
            select(
                ApprovalTaskRecord.step_order,
                ApprovalTaskRecord.role,
                ApprovalTaskRecord.clause_key,
            )
            .where(ApprovalTaskRecord.request_id == uuid.UUID(request_id))
            .order_by(ApprovalTaskRecord.step_order)
        )
        return [row for row in rows.all()]


async def _table_count(model: Any) -> int:
    async with SessionFactory() as session:
        return int(await session.scalar(select(func.count()).select_from(model)) or 0)


async def _patch_policy(
    admin: AsyncClient, category_id: str, policy: dict[str, Any]
) -> dict[str, Any]:
    current = await admin.get(f"/api/v1/categories/{category_id}")
    assert current.status_code == 200, current.text
    response = await admin.put(
        f"/api/v1/admin/categories/{category_id}/approval-policy",
        json={
            "approval_policy": policy,
            "expected_version": current.json()["version"],
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture(name="world")
async def _world_fixture(_approvals_world: World) -> AsyncIterator[World]:  # noqa: F811
    """复用审批测试的 `world` 夹具，注册成本模块的 `world`。

    为什么要绕一圈：本模块还需要一个 autouse 的条款清理夹具在它之后拆（见下），
    pytest 按**参数名**解析夹具，所以参数必须叫 `_approvals_world`（导入名），
    而用例里想要的仍是最短的那个名字。
    """
    yield _approvals_world


@pytest.fixture(autouse=True)
async def clean_clauses(world: World) -> AsyncIterator[None]:
    """按前缀清理测试条款，**并且必须赶在 `user_factory` 删账号之前**。

    为什么挂在 `world` 上而不是 `scope="module"`：条款的 `confirmed_by` 外键指向
    `users`（RESTRICT），而 `user_factory` 在用例结束时就把账号删了 ——
    模块级的清理排在那之后，第一次跑就撞过 `clauses_confirmed_by_fkey`。
    依赖 `world` 能让本 fixture 先拆、`user_factory` 后拆。
    前后都清：上一次跑崩留下的残骸不会让这一次变红
    （部分唯一索引 `uq_clauses_active_confirmed` 会因此拒绝确认同名条款）。
    """
    async with SessionFactory() as session:
        await session.execute(delete(ClauseRecord).where(ClauseRecord.clause_key.like(f"{PREFIX}%")))
        await session.commit()
    yield
    async with SessionFactory() as session:
        await session.execute(delete(ClauseRecord).where(ClauseRecord.clause_key.like(f"{PREFIX}%")))
        await session.commit()


# ---------------------------------------------------------------- 15.5 确认接口


async def test_confirm_clause_twice_conflicts(
    world: World, admin_client: AsyncClient
) -> None:
    key = _key("CONFIRM")
    candidate = await _make_clause(key=key, required_roles=["DEPT_MANAGER"], confirm=False)
    assert candidate.confirmed_at is None

    listed = await admin_client.get("/api/v1/admin/clauses")
    assert listed.status_code == 200, listed.text
    listed_keys = {row["clause_key"]: row for row in listed.json()["rows"]}
    assert key in listed_keys, "确认页必须能看到待确认的候选"
    assert listed_keys[key]["confirmed"] is False
    assert listed.json()["pending"] >= 1

    confirmed = await admin_client.post(f"/api/v1/admin/clauses/{candidate.id}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert body["confirmed"] is True
    assert body["confirmed_at"] is not None
    # 确认人必须是当前管理员（仓库层写进去的那一位）
    async with SessionFactory() as session:
        stored = await session.get(ClauseRecord, candidate.id)
    assert stored is not None and stored.confirmed_by is not None

    again = await admin_client.post(f"/api/v1/admin/clauses/{candidate.id}/confirm")
    assert again.status_code == 409, again.text
    assert again.json()["error"]["code"] == "CONFLICT"


# ---------------------------------------------------------------- 15.1 覆盖矩阵


async def test_coverage_matrix_three_classes(
    world: World, admin_client: AsyncClient
) -> None:
    unverifiable_key = _key("UNVERIFIABLE")
    gap_key = _key("GAP")
    # 没有 required_roles → 不可机械核查（与库里有哪些策略无关）
    await _make_clause(key=unverifiable_key, required_roles=[])
    # 要求 FINANCE 且条件从 0 分起 → 世界里的策略在低金额档没有 FINANCE，必然缺口
    await _make_clause(key=gap_key, required_roles=["FINANCE"], condition={"gte": ["amount_fen", 0]})

    response = await admin_client.get("/api/v1/admin/policy/coverage")
    assert response.status_code == 200, response.text
    body = response.json()

    assert set(body) >= {"rows", "implemented", "unverifiable", "gap"}
    assert body["implemented"] + body["unverifiable"] + body["gap"] == len(body["rows"])
    statuses = {row["status"] for row in body["rows"]}
    assert statuses <= {"IMPLEMENTED", "UNVERIFIABLE", "GAP"}, statuses

    rows = {row["clause_key"]: row for row in body["rows"]}
    assert rows[unverifiable_key]["status"] == "UNVERIFIABLE"
    assert rows[unverifiable_key]["reason"], "不可机械核查必须带上原因"
    assert rows[gap_key]["status"] == "GAP"
    assert rows[gap_key]["gaps"], "缺口必须指到具体策略"
    assert all(gap["detail"] for gap in rows[gap_key]["gaps"])


# ---------------------------------------------------------------- 15.3 运行时锚点


async def test_submit_fills_clause_key_from_policy_step(
    world: World, admin_client: AsyncClient
) -> None:
    bound = await _make_clause(key=_key("STEP"), required_roles=["DEPT_MANAGER"])
    await _patch_policy(
        admin_client,
        world.category["id"],
        {
            "steps": [
                {
                    "order": 10,
                    "role": "DEPT_MANAGER",
                    "mode": "SINGLE",
                    "when": {"gte": ["amount_fen", 0]},
                    "clause_key": bound.clause_key,
                    "clause_version": bound.version,
                },
                {"order": 20, "role": "DEPT_HEAD", "mode": "SINGLE", "when": {"gte": ["amount_fen", 100_000]}},
            ],
            "skip_when_framework_contract": False,
        },
    )

    # 第 20 级要 DEPT_HEAD 才有人可审（世界默认只造了部门主管）
    await world.make(["DEPT_HEAD"], uuid.UUID(world.department["id"]))
    submitted = await _submit(
        world.requester, world.category["id"], "带条款锚点的申请", 200_000
    )
    world.requests.append(uuid.UUID(submitted["id"]))
    tasks = await _tasks_of(submitted["id"])

    by_order = {row[0]: row for row in tasks}
    # 绑了条款的那一级带上锚点；没绑的**保持 NULL**（历史行为不变）
    assert by_order[10][2] == bound.clause_key
    assert by_order[20][2] is None


# ---------------------------------------------------------------- 15.4 偏差报告


async def test_deviation_report_missing_alerts_and_extra_only_records(
    world: World, admin_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    alert_key = _key("ALERT")
    info_key = _key("EXTRA")
    alert_record = await _make_clause(
        key=alert_key,
        required_roles=["DEPT_MANAGER", "GM"],
        condition={"gte": ["amount_fen", 0]},
    )
    info_record = await _make_clause(
        key=info_key,
        required_roles=["DEPT_MANAGER"],
        condition={"gte": ["amount_fen", 0]},
    )
    await _patch_policy(
        admin_client,
        world.category["id"],
        {
            "steps": [
                {
                    "order": 10,
                    "role": "DEPT_MANAGER",
                    "mode": "SINGLE",
                    "when": {"gte": ["amount_fen", 0]},
                    "clause_key": alert_record.clause_key,
                    "clause_version": alert_record.version,
                },
                {
                    "order": 20,
                    "role": "DEPT_HEAD",
                    "mode": "SINGLE",
                    "when": {"gte": ["amount_fen", 100_000]},
                    "clause_key": info_record.clause_key,
                    "clause_version": info_record.version,
                },
            ],
            "skip_when_framework_contract": False,
        },
    )

    head_client, _ = await world.make(["DEPT_HEAD"], uuid.UUID(world.department["id"]))
    submitted = await _submit(world.requester, world.category["id"], "偏差报告用例", 200_000)
    world.requests.append(uuid.UUID(submitted["id"]))

    # APPROVED 才是“实际执行”；只有把两级都真实处理完，
    # 这条用例才能同时验证 MISSING 和 EXTRA。PENDING 会被新口径排除。
    async with SessionFactory() as session:
        manager_id = await session.scalar(
            select(ApprovalTaskRecord.id).where(
                ApprovalTaskRecord.request_id == uuid.UUID(submitted["id"]),
                ApprovalTaskRecord.role == "DEPT_MANAGER",
            )
        )
        head_id = await session.scalar(
            select(ApprovalTaskRecord.id).where(
                ApprovalTaskRecord.request_id == uuid.UUID(submitted["id"]),
                ApprovalTaskRecord.role == "DEPT_HEAD",
            )
        )
    assert manager_id is not None and head_id is not None
    manager_approval = await world.manager.post(
        f"/api/v1/approvals/tasks/{manager_id}/approve", json={"version": 1}
    )
    assert manager_approval.status_code == 200, manager_approval.text
    head_approval = await head_client.post(
        f"/api/v1/approvals/tasks/{head_id}/approve", json={"version": 1}
    )
    assert head_approval.status_code == 200, head_approval.text

    response = await admin_client.get("/api/v1/admin/policy/deviations")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["anchored_requests"] >= 1

    mine = {
        row["clause_key"]: row
        for row in body["rows"]
        if row["request_id"] == submitted["id"]
    }
    # 缺级：ALERT，且点名缺了谁
    assert mine[alert_key]["kind"] == "MISSING"
    assert mine[alert_key]["level"] == "ALERT"
    assert mine[alert_key]["missing"] == ["GM"]
    # 多级：只记录，不告警
    assert mine[info_key]["kind"] == "EXTRA"
    assert mine[info_key]["level"] == "INFO"
    assert mine[info_key]["extra"] == ["DEPT_HEAD"]
    assert body["alert_count"] >= 1
    assert body["info_count"] >= 1

    analysis = await admin_client.get("/api/v1/admin/policy/deviations/analysis")
    assert analysis.status_code == 200, analysis.text
    analysis_body = analysis.json()
    assert analysis_body["metrics"]["alert_count"] >= 1
    assert analysis_body["metrics"]["info_count"] >= 1
    analysis_rows = {
        row["clause_key"]: row
        for row in analysis_body["findings"]
        if row["request_id"] == submitted["id"]
    }
    assert analysis_rows[alert_key]["missing_labels"] == ["总经理"]
    assert analysis_rows[alert_key]["decision_available"] is True
    assert analysis_rows[alert_key]["policy_version"] == 2
    assert "不能把 0 条偏差解释为全局合规" in analysis_body["limitations"]

    write_models = (
        ChatSessionRecord,
        ChatMessageRecord,
        AgentRunRecord,
        ApprovalFlowRecord,
        ApprovalTaskRecord,
        RequestEventRecord,
    )
    counts_before = [await _table_count(model) for model in write_models]

    class FakeExplanationModel:
        name = "fake-policy-explainer"

        async def stream(self, **_: Any):
            yield json.dumps(
                {
                    "summary": "缺级告警集中在本次测试申请。",
                    "impact": "缺级可能让内控复核被绕过。",
                    "recommendations": ["核查 GM 候选人配置。"],
                    "limitations": ["当前结论只覆盖已评估申请。"],
                },
                ensure_ascii=False,
            )

    monkeypatch.setattr(
        policy_boundary,
        "policy_chat_model",
        lambda: FakeExplanationModel(),
    )
    explained = await admin_client.post(
        "/api/v1/admin/policy/deviations/explain?expression=llm"
    )
    assert explained.status_code == 200, explained.text
    explanation_body = explained.json()
    assert explanation_body["used_model"] is True
    assert explanation_body["model_name"] == "fake-policy-explainer"
    assert "缺级" in explanation_body["explanation"]["summary"]
    assert explanation_body["explanation"]["recommendations"] == ["核查 GM 候选人配置。"]
    counts_after = [await _table_count(model) for model in write_models]
    assert counts_after == counts_before


async def test_explain_requires_configured_model(
    admin_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(policy_boundary, "policy_chat_model", lambda: None)

    response = await admin_client.post(
        "/api/v1/admin/policy/deviations/explain?expression=llm"
    )

    assert response.status_code == 503, response.text
    assert response.json()["error"]["code"] == "POLICY_EXPLANATION_MODEL_UNAVAILABLE"
