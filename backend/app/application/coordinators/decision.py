"""只读决策详情与重放（阶段 2）。

权限与申请详情同一套可见范围；重放只使用 `decision_records` 的快照。
"""

from __future__ import annotations

import uuid
from typing import Any

from app.domain.approval_engine import resolve_approval_chain
from app.domain.decision import (
    DECISION_ENGINE_VERSION,
    decision_output,
    policy_snapshot_compatible,
    replay_compatibility,
)
from app.domain.org import descendant_ids, parent_map
from app.domain.permissions import resolve_request_scope
from app.domain.rules import RuleError
from app.errors import BusinessError, NotFoundError
from app.infrastructure.repositories.approval_repo import ApprovalRepository
from app.infrastructure.repositories.catalog_repo import CatalogRepository
from app.infrastructure.repositories.decision_repo import DecisionRepository
from app.infrastructure.repositories.purchase_repo import PurchaseRepository


class DecisionCoordinator:
    def __init__(
        self,
        *,
        requests: PurchaseRepository,
        catalog: CatalogRepository,
        decisions: DecisionRepository,
        approvals: ApprovalRepository,
    ) -> None:
        self._requests = requests
        self._catalog = catalog
        self._decisions = decisions
        self._approvals = approvals

    async def _visible_request(
        self,
        request_id: uuid.UUID,
        *,
        actor_id: uuid.UUID,
        roles: list[str],
        department_id: uuid.UUID | None,
    ) -> dict[str, Any]:
        scope = resolve_request_scope(
            roles, actor_id=actor_id, department_id=department_id
        )
        if not scope.sees_all and department_id is not None:
            departments = await self._catalog.list_departments(only_active=False)
            parents = parent_map((row.id, row.parent_id) for row in departments)
            scope = resolve_request_scope(
                roles,
                actor_id=actor_id,
                department_id=department_id,
                sub_department_ids=descendant_ids(department_id, parents),
            )
        record = await self._requests.get_request(
            request_id, scope=scope, actor_id=actor_id
        )
        if record is None:
            raise NotFoundError("采购申请不存在，或不在你的可见范围内")
        return {
            "id": record.id,
            "department_id": record.department_id,
            "requester_id": record.requester_id,
        }

    async def detail(
        self,
        request_id: uuid.UUID,
        *,
        actor_id: uuid.UUID,
        roles: list[str],
        department_id: uuid.UUID | None,
    ) -> dict[str, Any]:
        await self._visible_request(
            request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )
        record = await self._decisions.get_by_request(request_id)
        if record is None:
            raise NotFoundError("这笔申请还没有提交时决策记录")

        tasks = await self._approvals.list_tasks(request_id=request_id)
        flow = await self._approvals.get_flow(request_id)
        current_order = int(flow.current_step_order) if flow else 0
        current = [
            self._task_body(task)
            for task in tasks
            if int(task.step_order) == current_order
        ]
        actual = [
            self._task_body(task)
            for task in tasks
            if task.status in {"APPROVED", "REJECTED"}
        ]
        return {
            "request_id": record.request_id,
            "policy_version": int(record.policy_version),
            "engine_version": record.engine_version,
            "input_snapshot": dict(record.input_snapshot),
            "policy_snapshot": dict(record.policy_snapshot),
            "policy_snapshot_schema_version": int(record.policy_snapshot_schema_version),
            "clause_snapshots": list(record.clause_snapshots),
            "original_chain": list(record.output_chain),
            "planned_chain": list(record.output_chain),
            "current_chain": current,
            "actual_chain": actual,
            "divergence": self._divergence(
                list(record.output_chain), actual
            ),
            "replay_compatibility": replay_compatibility(record.engine_version).value,
            "created_at": record.created_at,
        }

    async def replay(
        self,
        request_id: uuid.UUID,
        *,
        actor_id: uuid.UUID,
        roles: list[str],
        department_id: uuid.UUID | None,
    ) -> dict[str, Any]:
        await self._visible_request(
            request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )
        record = await self._decisions.get_by_request(request_id)
        if record is None:
            raise NotFoundError("这笔申请还没有提交时决策记录")

        original = list(record.output_chain)
        compatibility = replay_compatibility(record.engine_version)
        schema_compatible = policy_snapshot_compatible(
            int(record.policy_snapshot_schema_version)
        )
        if compatibility.value == "INCOMPATIBLE" or not schema_compatible:
            return {
                "request_id": request_id,
                "engine_version": record.engine_version,
                "policy_snapshot_schema_version": int(
                    record.policy_snapshot_schema_version
                ),
                "compatible": False,
                "replayed": False,
                "matches_original": None,
                "original_chain": original,
                "replayed_chain": [],
                "message": (
                    "当前引擎或快照结构版本不兼容，只能查看历史结果。"
                ),
            }

        try:
            replayed = decision_output(
                resolve_approval_chain(
                    dict(record.policy_snapshot),
                    dict(record.input_snapshot),
                )
            )
        except RuleError as exc:
            raise BusinessError(
                f"决策快照无法被当前引擎重放：{exc}",
                status_code=422,
                code="DECISION_SNAPSHOT_INVALID",
            ) from exc

        matches = replayed == original
        return {
            "request_id": request_id,
            "engine_version": record.engine_version,
            "policy_snapshot_schema_version": int(
                record.policy_snapshot_schema_version
            ),
            "compatible": True,
            "replayed": True,
            "matches_original": matches,
            "original_chain": original,
            "replayed_chain": replayed,
            "message": "" if matches else "重放结果与提交时记录不一致，请核查引擎版本语义。",
        }

    @staticmethod
    def _task_body(task: Any) -> dict[str, Any]:
        return {
            "step_order": int(task.step_order),
            "role": str(task.role),
            "mode": str(task.mode),
            "status": str(task.status),
            "clause_key": task.clause_key,
            "clause_version": task.clause_version,
        }

    @staticmethod
    def _divergence(
        planned: list[dict[str, Any]], actual: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        planned_roles = {str(item["role"]) for item in planned if item.get("role")}
        actual_roles = {str(item["role"]) for item in actual if item.get("role")}
        missing = sorted(planned_roles - actual_roles)
        extra = sorted(actual_roles - planned_roles)
        if not missing and not extra:
            return None
        return {"missing": missing, "extra": extra}


__all__ = ["DECISION_ENGINE_VERSION", "DecisionCoordinator"]
