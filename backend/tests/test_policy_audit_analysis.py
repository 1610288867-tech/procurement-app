"""阶段 5C-A：偏差证据卡必须使用报告口径与真实任务轨迹。"""

import uuid
from dataclasses import dataclass

import pytest

from app.application.coordinators.policy_audit import PolicyAuditCoordinator
from app.domain.clause import ClauseSpec

pytestmark = pytest.mark.unit


REQUEST_ID = uuid.UUID("00000000-0000-4000-8000-000000000001")


@dataclass(frozen=True)
class _ClauseRecord:
    clause_key: str
    version: int
    required_roles: tuple[str, ...]
    condition: dict


@dataclass(frozen=True)
class _Task:
    step_order: int
    role: str
    status: str


class _ClauseRepository:
    async def list_for_anchors(self, pairs):
        specs = {
            ("RULE-MISSING", 1): _ClauseRecord(
                "RULE-MISSING", 1, ("DEPT_MANAGER", "GM"), {}
            ),
            ("RULE-EXTRA", 1): _ClauseRecord("RULE-EXTRA", 1, ("DEPT_MANAGER",), {}),
        }
        return [specs[pair] for pair in pairs]

    @staticmethod
    def to_spec(record):
        return ClauseSpec(
            clause_key=record.clause_key,
            version=record.version,
            required_roles=record.required_roles,
            condition=record.condition,
            confirmed=True,
        )


class _ApprovalRepository:
    def __init__(self, rows, tasks):
        self.rows = rows
        self.tasks = tasks

    async def list_clause_deviations(self):
        return self.rows

    async def count_unanchored_requests(self):
        return 0

    async def list_tasks(self, *, flow_id=None, request_id=None):
        assert request_id == REQUEST_ID
        return self.tasks


class _DecisionReader:
    async def get_by_request(self, request_id):
        assert request_id == REQUEST_ID

        @dataclass(frozen=True)
        class _Record:
            policy_version: int
            engine_version: str
            output_chain: list[dict]

        return _Record(
            policy_version=7,
            engine_version="approval-chain@1",
            output_chain=[
                {"role": "DEPT_MANAGER"},
                {"role": "DEPT_HEAD"},
                {"role": "GM"},
            ],
        )


async def test_same_request_findings_share_deduplicated_actual_tasks() -> None:
    rows = [
        {
            "request_id": REQUEST_ID,
            "request_code": "PR-2026-SAME",
            "request_title": "多条款同单",
            "request_status": "SOURCING",
            "flow_status": "COMPLETED",
            "clause_key": "RULE-MISSING",
            "clause_version": 1,
            "role": "GM",
            "task_status": "PENDING",
        },
        {
            "request_id": REQUEST_ID,
            "request_code": "PR-2026-SAME",
            "request_title": "多条款同单",
            "request_status": "SOURCING",
            "flow_status": "COMPLETED",
            "clause_key": "RULE-MISSING",
            "clause_version": 1,
            "role": "DEPT_MANAGER",
            "task_status": "APPROVED",
        },
        {
            "request_id": REQUEST_ID,
            "request_code": "PR-2026-SAME",
            "request_title": "多条款同单",
            "request_status": "SOURCING",
            "flow_status": "COMPLETED",
            "clause_key": "RULE-MISSING",
            "clause_version": 1,
            "role": "DEPT_HEAD",
            "task_status": "APPROVED",
        },
        {
            "request_id": REQUEST_ID,
            "request_code": "PR-2026-SAME",
            "request_title": "多条款同单",
            "request_status": "SOURCING",
            "flow_status": "COMPLETED",
            "clause_key": "RULE-EXTRA",
            "clause_version": 1,
            "role": "DEPT_MANAGER",
            "task_status": "APPROVED",
        },
        {
            "request_id": REQUEST_ID,
            "request_code": "PR-2026-SAME",
            "request_title": "多条款同单",
            "request_status": "SOURCING",
            "flow_status": "COMPLETED",
            "clause_key": "RULE-EXTRA",
            "clause_version": 1,
            "role": "DEPT_HEAD",
            "task_status": "APPROVED",
        },
        {
            "request_id": REQUEST_ID,
            "request_code": "PR-2026-SAME",
            "request_title": "多条款同单",
            "request_status": "SOURCING",
            "flow_status": "COMPLETED",
            "clause_key": "RULE-EXTRA",
            "clause_version": 1,
            "role": "GM",
            "task_status": "PENDING",
        },
    ]
    tasks = [_Task(10, "DEPT_MANAGER", "APPROVED"), _Task(20, "DEPT_HEAD", "APPROVED")]
    coordinator = PolicyAuditCoordinator(
        clauses=_ClauseRepository(),
        catalog=None,
        approvals=_ApprovalRepository(rows, tasks),
        decisions=_DecisionReader(),
        uow=None,
    )

    analysis = await coordinator.deviation_analysis()

    assert analysis.metrics.actual_evaluated_requests == 1
    assert [finding.kind for finding in analysis.findings] == ["MISSING", "EXTRA"]
    assert all(finding.planned_roles == ("部门主管", "部门负责人", "总经理") for finding in analysis.findings)
    assert all(finding.actual_roles == ("部门主管", "部门负责人") for finding in analysis.findings)
