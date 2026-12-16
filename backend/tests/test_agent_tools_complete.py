"""Agent V3：品类目录、完整草稿与提交预演工具的契约测试。"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from app.application.coordinators.auth import Principal
from app.application.tools import run_tool, tool_specs
from app.errors import NotFoundError

pytestmark = pytest.mark.unit


class _Purchase:
    def __init__(self) -> None:
        self.category = SimpleNamespace(
            id=uuid.UUID("33333333-3333-3333-3333-333333333333"),
            name="电脑设备",
            code="CAT-IT",
            form_schema={
                "type": "object",
                "properties": {"purpose": {"type": "string", "title": "用途"}},
                "required": ["purpose"],
            },
            approval_policy={"secret": "must-not-leak"},
            active=True,
        )

    async def list_categories_for_agent(self):
        return [self.category]

    async def get_category(self, category_id):
        return self.category if category_id == self.category.id else None


class _PreviewPurchase:
    def __init__(self) -> None:
        self.request_id = uuid.uuid4()

    async def get_request_detail_by_code(self, **kwargs):
        assert kwargs["code"] == "PR-2026-0001"
        record = SimpleNamespace(
            id=self.request_id,
            code="PR-2026-0001",
            title="买电脑",
            status="DRAFT",
        )
        return record, [], []

    async def submission_preview(self, **kwargs):
        assert kwargs["request_id"] == self.request_id
        return {
            "request_id": str(self.request_id),
            "request_version": 3,
            "previewed_at": "2026-11-28T00:00:00Z",
            "can_submit": False,
            "policy_version": 2,
            "approval_steps": [
                {
                    "order": 1,
                    "role": "DEPT_MANAGER",
                    "mode": "SINGLE",
                    "source": "policy",
                    "clause_key": None,
                    "candidate_count": 1,
                    "planned_task_count": 1,
                    "reason": "金额达到门槛",
                }
            ],
            "budget": {
                "budget_id": str(uuid.uuid4()),
                "year": 2026,
                "total_fen": 1_000_000,
                "reserved_fen": 100_000,
                "spent_fen": 50_000,
                "available_fen": 850_000,
                "required_fen": 900_000,
                "projected_available_fen": -50_000,
            },
            "issues": [
                {
                    "area": "BUDGET",
                    "code": "BUDGET_INSUFFICIENT",
                    "message": "预算不足",
                }
            ],
        }


class _MissingPurchase:
    async def get_request_detail_by_code(self, **kwargs):
        raise NotFoundError(f"采购申请不存在，或你没有权限查看：{kwargs['code']}")


class _Approval:
    pass


class _ReferencePurchase:
    def __init__(self) -> None:
        self.request_id = uuid.uuid4()
        self.seen_request_id: uuid.UUID | None = None

    async def list_requests(self, **_: object):
        record = SimpleNamespace(
            id=self.request_id,
            code="PR-2026-0001",
            title="买电脑",
            status="DRAFT",
            amount_total=1_000,
            urgency="NORMAL",
            created_at=None,
            submitted_at=None,
        )
        return [record], 1

    async def get_request_detail(self, **kwargs):
        self.seen_request_id = kwargs["request_id"]
        record = SimpleNamespace(
            id=self.request_id,
            code="PR-2026-0001",
            title="买电脑",
            status="DRAFT",
            amount_total=1_000,
            urgency="NORMAL",
            created_at=None,
            submitted_at=None,
        )
        return record, [], []


def _actor() -> Principal:
    return Principal(
        id=uuid.uuid4(),
        username="requester",
        full_name="申请人",
        department_id=uuid.uuid4(),
        roles=("REQUESTER",),
    )


async def test_category_tool_returns_usable_fields_without_policy() -> None:
    outcome = await run_tool(
        name="list_purchase_categories",
        arguments={},
        specs=tool_specs(),
        actor=_actor(),
        purchase=_Purchase(),
        approval=_Approval(),
    )

    assert outcome.ok is True
    category = outcome.payload["categories"][0]
    assert category["name"] == "电脑设备"
    assert category["form_fields"] == [
        {
            "name": "purpose",
            "title": "用途",
            "type": "string",
            "format": None,
            "required": True,
        }
    ]
    assert "approval_policy" not in str(outcome.payload)
    assert "secret" not in str(outcome.payload)
    assert "draft_readiness" not in outcome.payload, (
        "V1 工具路径没有显式建单意图时不得泄漏实验 readiness"
    )


async def test_category_tool_reports_deterministic_draft_readiness() -> None:
    outcome = await run_tool(
        name="list_purchase_categories",
        arguments={
            "draft_intent": {
                "request_text": "买一批电脑，用途填“新员工设备”，还没想好数量和单价。",
                "purpose": "新员工设备",
            }
        },
        specs=tool_specs(),
        actor=_actor(),
        purchase=_Purchase(),
        approval=_Approval(),
    )

    assert outcome.ok is True
    readiness = outcome.payload["draft_readiness"]
    assert readiness["category_known"] is False
    assert readiness["purpose_known"] is True
    assert readiness["quantity_known"] is False
    assert readiness["unit_price_known"] is False
    assert readiness["allow_create"] is False
    assert "quantity" in readiness["missing_fields"]
    assert "unit_price" in readiness["missing_fields"]


async def test_request_list_issues_reference_and_reference_tool_resolves_it() -> None:
    purchase = _ReferencePurchase()
    listed = await run_tool(
        name="list_my_purchase_requests",
        arguments={"limit": 1},
        specs=tool_specs(),
        actor=_actor(),
        purchase=purchase,
        approval=_Approval(),
    )
    reference = listed.payload["requests"][0]["entity_ref"]
    assert reference == f"purchase-request:{purchase.request_id}"

    detail = await run_tool(
        name="get_purchase_request_by_reference",
        arguments={"reference": reference},
        specs=tool_specs(),
        actor=_actor(),
        purchase=purchase,
        approval=_Approval(),
    )
    assert detail.ok is True
    assert detail.payload["code"] == "PR-2026-0001"
    assert purchase.seen_request_id == purchase.request_id

    invalid = await run_tool(
        name="get_purchase_request_by_reference",
        arguments={"reference": "purchase-request:not-a-uuid"},
        specs=tool_specs(),
        actor=_actor(),
        purchase=purchase,
        approval=_Approval(),
    )
    assert invalid.ok is False
    assert "实体引用不合法" in invalid.payload["error"]


async def test_submission_preview_tool_uses_existing_preview_and_hides_ids() -> None:
    outcome = await run_tool(
        name="preview_purchase_submission",
        arguments={"code": "PR-2026-0001"},
        specs=tool_specs(),
        actor=_actor(),
        purchase=_PreviewPurchase(),
        approval=_Approval(),
    )

    assert outcome.ok is True
    assert outcome.payload["code"] == "PR-2026-0001"
    assert outcome.payload["can_submit"] is False
    assert outcome.payload["approval_steps"][0]["role"] == "DEPT_MANAGER"
    assert outcome.payload["budget"]["projected_available_fen"] == -50_000
    assert "request_id" not in outcome.payload
    assert "budget_id" not in outcome.payload["budget"]


async def test_complete_draft_proposal_contains_all_confirmed_content() -> None:
    category_id = "33333333-3333-3333-3333-333333333333"
    outcome = await run_tool(
        name="create_purchase_draft",
        arguments={
            "title": "采购笔记本电脑 6 台",
            "category_id": category_id,
            "reason": "新员工入职",
            "needed_on": "2026-12-20",
            "urgency": "URGENT",
            "form_data": {"purpose": "新员工入职设备"},
            "items": [
                {
                    "name": "笔记本电脑",
                    "spec": "i7/32G",
                    "quantity": 6,
                    "unit": "台",
                    "unit_price_fen": 1_000_000,
                }
            ],
        },
        specs=tool_specs(),
        actor=_actor(),
        purchase=_Purchase(),
        approval=_Approval(),
    )

    assert outcome.ok is True
    assert outcome.payload["status"] == "PENDING_CONFIRMATION"
    assert outcome.payload["proposal_id"]
    draft = outcome.payload["draft"]
    assert draft["needed_on"] == "2026-12-20"
    assert draft["urgency"] == "URGENT"
    assert draft["form_data"] == {"purpose": "新员工入职设备"}
    assert draft["items"][0]["unit"] == "台"
    assert draft["items"][0]["unit_price_fen"] == 1_000_000


async def test_create_purchase_draft_rejects_disabled_category() -> None:
    purchase = _Purchase()
    purchase.category.active = False
    outcome = await run_tool(
        name="create_purchase_draft",
        arguments={
            "title": "停用品类不能建单",
            "category_id": str(purchase.category.id),
            "needed_on": "2026-12-20",
            "urgency": "NORMAL",
            "form_data": {"purpose": "测试"},
            "items": [
                {
                    "name": "电脑",
                    "quantity": 1,
                    "unit": "台",
                    "unit_price_fen": 100_000,
                }
            ],
        },
        specs=tool_specs(),
        actor=_actor(),
        purchase=purchase,
        approval=_Approval(),
    )
    assert outcome.ok is False
    assert "停用" in str(outcome.payload)


async def test_not_found_tool_error_does_not_echo_the_identifier() -> None:
    outcome = await run_tool(
        name="get_purchase_request",
        arguments={"code": "PR-OUTSIDER-SECRET"},
        specs=tool_specs(),
        actor=_actor(),
        purchase=_MissingPurchase(),
        approval=_Approval(),
    )
    assert outcome.ok is False
    assert "PR-OUTSIDER-SECRET" not in str(outcome.payload)
