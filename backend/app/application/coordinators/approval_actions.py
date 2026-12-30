"""审批动作层：待办、详情、认领、通过、驳回和收尾。

审批链规划与预演仍由 `approval.py` 承接；本 mixin 只处理
“已经存在审批流之后的读取与状态推进”。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from app.application.coordinators.approval_core import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    ApprovalOpsCore,
)
from app.application.ports import ApprovalTaskView, PurchaseRequestView
from app.domain.enums import (
    FLOW_APPROVED,
    FLOW_CANCELLED,
    FLOW_REJECTED,
    FLOW_RUNNING,
    MODE_ALL,
    TASK_APPROVED,
    TASK_PENDING,
    TASK_REJECTED,
    RequestStatus,
)
from app.domain.events import APPROVAL_COMPLETED, APPROVAL_REJECTED
from app.domain.permissions import DEPARTMENT_SCOPED_ROLES, RequestScope
from app.errors import (
    BusinessError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
)


class ApprovalActionOpsMixin(ApprovalOpsCore):
    # ================================================================ 待办

    async def list_todo(
        self,
        *,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None = None,
        limit: int = DEFAULT_PAGE_SIZE,
        offset: int = 0,
    ) -> tuple[list[tuple[ApprovalTaskView, Any, Any, Any, Any]], int]:
        """我的待办：**只列当前这一级**、**只列本部门范围**，且一次 JOIN 查完。

        `department_id` 是**部门级角色的范围来源**（`DEPT_MANAGER` / `DEPT_HEAD`）：
        没有它，同一个角色名会跨部门看到并批掉别人的任务。
        全公司角色（采购 / 财务 / GM / 管理员）不受影响 —— 判据在
        `domain/permissions.resolve_visibility`，与申请列表用的是同一套。
        """
        scope = await self._scope_for(
            actor_id=actor_id, roles=roles, department_id=department_id
        )
        page_size = max(1, min(limit, MAX_PAGE_SIZE))
        rows, total = await self._approvals.list_todo(
            actor_id=actor_id,
            my_roles=list(roles),
            scope=scope,
            limit=page_size,
            offset=max(0, offset),
        )
        return list(rows), total

    async def get_task_detail(
        self,
        *,
        task_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None = None,
    ) -> tuple[ApprovalTaskView, Any, Any, Sequence[Any]]:
        """任务详情：任务 + 申请 + 品类 + 审批链全貌。

        非当前级 → 403：任务对他**可见**（他有这个角色），只是还没轮到他。
        连角色都不匹配 → 403 同样成立（"这条不该你审"）。
        部门不符 → 403（与待办列表同一套范围判据：列表里看不到的，换个 id 也点不开）。
        """
        task = await self._approvals.get_task(task_id)
        if task is None:
            raise NotFoundError(f"审批任务不存在：{task_id}")

        flow = await self._approvals.get_flow(task.request_id)
        if flow is None:  # pragma: no cover - 任务有外键指向流，理论上到不了
            raise NotFoundError("审批流不存在")
        if task.step_order != flow.current_step_order:
            raise PermissionDeniedError(
                f"这张单子现在在第 {flow.current_step_order} 级，还没轮到第 {task.step_order} 级"
            )

        request = await self._requests.get_request(
            task.request_id, scope=await self._any_scope(), actor_id=actor_id
        )
        if request is None:  # pragma: no cover
            raise NotFoundError("申请不存在")
        await self._assert_can_act(
            task=task,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
            request=request,
        )
        category = await self._catalog.get_category(request.category_id)
        tasks = await self._approvals.list_tasks(flow_id=flow.id)
        return task, request, category, tasks

    async def list_flow(self, *, request_id: uuid.UUID) -> tuple[Any, Sequence[Any]]:
        """审批链进度（申请人与审批人都能看）：流 + 全部任务。

        一眼能看出"卡在谁那里"，所以它不限制"只能看自己的"——
        调用方（边界层）已经先把申请的可见范围校验过了。
        """
        flow = await self._approvals.get_flow(request_id)
        if flow is None:
            raise NotFoundError("这张申请还没有审批流（可能还没提交）")
        tasks = await self._approvals.list_tasks(flow_id=flow.id)
        return flow, tasks

    # ================================================================ 决定

    async def claim(
        self,
        *,
        task_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None = None,
        expected_version: int,
    ) -> ApprovalTaskView:
        """认领：`assignee_id` 从 NULL 置为当前用户（抢单）。

        只有未认领的**或签**任务能被认领：会签在建任务时就预分配了人，
        "所有人都要通过"与"谁抢到算谁的"语义互斥。
        """
        task, flow = await self._load_actionable(
            task_id=task_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )
        if task.assignee_id is not None:
            raise ConflictError("该任务已经被认领")
        if task.mode == MODE_ALL:
            raise ConflictError("会签任务在建单时就已指定审批人，不能认领")

        claimed = await self._approvals.claim(
            task_id=task_id,
            actor_id=actor_id,
            expected_version=expected_version,
            current_step_order=flow.current_step_order,
            # 职责分离：提交人抢不到自己的单（见 `_assert_can_act` 的说明）
            request_id=task.request_id,
        )
        if not claimed:
            raise ConflictError("该任务已被他人认领，或版本已过期，请刷新")
        await self._events.append(
            request_id=task.request_id,
            event_type="APPROVAL_CLAIMED",
            actor_id=actor_id,
            from_status=RequestStatus.IN_APPROVAL.value,
            to_status=RequestStatus.IN_APPROVAL.value,
            payload={"task_id": str(task_id), "step_order": task.step_order},
        )
        await self._uow.commit()
        reloaded = await self._approvals.get_task(task_id)
        if reloaded is None:  # pragma: no cover
            raise NotFoundError("审批任务不存在")
        return reloaded

    async def approve(
        self,
        *,
        task_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None = None,
        expected_version: int,
        comment: str | None = None,
    ) -> dict[str, Any]:
        """通过：条件更新 → 判该级是否完成 → 完成则推进"当前级"或收尾整个流程。"""
        task, flow = await self._load_actionable(
            task_id=task_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )
        decided = await self._approvals.decide(
            task_id=task_id,
            expected_version=expected_version,
            current_step_order=flow.current_step_order,
            status=TASK_APPROVED,
            actor_id=actor_id,
            comment=(comment or "").strip() or None,
            # 职责分离：提交人不能批自己的申请（或签任务没有预分配人，必须在这里挡）
            request_id=task.request_id,
        )
        if not decided:
            raise ConflictError("该任务已被处理，或还没轮到这一级，请刷新后重试")

        event = await self._events.append(
            request_id=task.request_id,
            event_type="APPROVAL_APPROVED",
            actor_id=actor_id,
            from_status=RequestStatus.IN_APPROVAL.value,
            to_status=RequestStatus.IN_APPROVAL.value,
            payload={
                "task_id": str(task_id),
                "step_order": task.step_order,
                "role": task.role,
            },
        )
        await self._refresh_deviation_projection(event)

        outcome = await self._after_decision(
            flow=flow, step_order=task.step_order, actor_id=actor_id
        )
        await self._uow.commit()
        return outcome

    async def reject(
        self,
        *,
        task_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None = None,
        expected_version: int,
        comment: str,
    ) -> dict[str, Any]:
        """驳回：意见必填（它是申请人唯一能看到的理由），终止式。

        第一版只做**终止式**：任一级驳回，整张申请变 `REJECTED`。
        "回退式 / 补充式"进暂缓清单（见领域设计 4.5）。
        """
        reason = (comment or "").strip()
        if not reason:
            raise BusinessError("驳回必须填写意见", status_code=422, code="COMMENT_REQUIRED")

        task, flow = await self._load_actionable(
            task_id=task_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )
        decided = await self._approvals.decide(
            task_id=task_id,
            expected_version=expected_version,
            current_step_order=flow.current_step_order,
            status=TASK_REJECTED,
            actor_id=actor_id,
            comment=reason,
            request_id=task.request_id,
        )
        if not decided:
            raise ConflictError("该任务已被处理，或还没轮到这一级，请刷新后重试")

        # 后面的任务全部取消：单子已经结束了，不该再挂在别人待办里
        await self._approvals.cancel_pending_tasks(
            flow_id=flow.id, except_task_id=task_id
        )
        completed = await self._approvals.complete_flow(
            flow_id=flow.id,
            status=FLOW_REJECTED,
            expected_step_order=flow.current_step_order,
        )
        if not completed:
            raise ConflictError("审批流已被并发处理，驳回未完成，请刷新后重试")
        request = await self._push_request_status(
            request_id=task.request_id,
            actor_id=actor_id,
            target=RequestStatus.REJECTED,
            event_type=APPROVAL_REJECTED,
            payload={"step_order": task.step_order, "role": task.role, "comment": reason},
        )
        # ---- M7：驳回要**释放预算预留**（与状态变更同一个事务）----
        # 三个释放入口里的第一个：驳回 / 撤回 / 付款结转。少一个就会让额度永久虚低，
        # 而且不会报错 —— 所以它和状态推进写在同一个事务、同一次提交里。
        await self._release_reservation(
            request_id=task.request_id, budget_id=request.budget_id
        )
        await self._uow.commit()
        return {
            "approved": False,
            "flow_status": FLOW_REJECTED,
            "request_status": RequestStatus.REJECTED.value,
            "comment": reason,
        }

    async def cancel_open_flow(self, *, request_id: uuid.UUID) -> None:
        """撤回时终止仍打开的审批链；调用方负责与主单状态同一事务提交。

        不删除任务：已认领/已决定的历史保留，只有 `PENDING` 任务变成
        `CANCELLED`，避免它们继续挂在前一级审批人的待办里。
        """
        flow = await self._approvals.get_flow(request_id)
        if flow is None or flow.status != FLOW_RUNNING:
            return
        await self._approvals.cancel_pending_tasks(flow_id=flow.id)
        completed = await self._approvals.complete_flow(
            flow_id=flow.id,
            status=FLOW_CANCELLED,
            expected_step_order=flow.current_step_order,
        )
        if not completed:
            raise ConflictError("审批流已被并发处理，撤回未完成，请刷新后重试")

    # ================================================================ 内部

    async def _load_actionable(
        self,
        *,
        task_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None = None,
    ) -> tuple[ApprovalTaskView, Any]:
        """把"这个任务现在能不能由这个人处理"一次查清。

        三种拒绝要分清：
          - 任务不存在 → 404
          - 不属于当前级 → **403**（可见，但还没轮到）
          - 不属于他（角色不符 / 部门不符 / 或签被别人认领了）→ **403**
        """
        task = await self._approvals.get_task(task_id)
        if task is None:
            raise NotFoundError(f"审批任务不存在：{task_id}")
        flow = await self._approvals.get_flow(task.request_id)
        if flow is None:  # pragma: no cover
            raise NotFoundError("审批流不存在")

        if task.step_order != flow.current_step_order:
            raise PermissionDeniedError(
                f"这张单子现在在第 {flow.current_step_order} 级，还没轮到第 {task.step_order} 级"
            )
        if task.status != TASK_PENDING:
            raise ConflictError(f"该任务已经处理过了（{task.status}）")

        await self._assert_can_act(
            task=task,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
            request=await self._request_of(task.request_id, actor_id),
        )
        return task, flow

    async def _assert_can_act(
        self,
        *,
        task: ApprovalTaskView,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
        request: Any,
    ) -> None:
        """是不是"该他审"。

        - **提交人本人 → 403**（职责分离：请购与审批必须分离。或签任务没有预分配人，
          只按角色可见，所以"建任务时剔除提交人"挡不住它，必须在这里也挡一次）；
        - 任务已预分配（会签）→ 必须是那个人；
        - 未认领（或签）→ 必须持有该角色，**并且看得到这张申请**；
        - 已被别人认领 → 只有认领人本人能处理。

        ============================ 为什么"部门范围"只加在或签那一支 ============================
        会签的候选人是**建链时按部门范围挑出来的**，两边本来就一致；
        再卡一次部门只会制造"被指派了却批不了"的死结。
        而或签**只有角色**这一个条件 —— 不补部门，同一个角色名就跨部门通行：
        行政部门的主管能看到、也能批掉采购部那一级的任务（实测确认过的越权面）。

        ============================ 部门范围必须带上子部门（实测踩到） ============================
        判定复用 `_scope_for`（与申请列表、待办列表同一套判据）：部门级角色的
        范围是**审批人所在部门 + 其子树**。之前这里直接调 `resolve_request_scope`
        且不传 `sub_department_ids`，范围被算成**只有本部门** —— 行政部主管
        反而批不了后勤组（子部门）的单子，与建链候选范围（申请部门及其上级链）
        恰好互相矛盾：建链选中了他、办事又把他挡在门外。
        """
        if actor_id == request.requester_id:
            raise PermissionDeniedError("申请人不能审批自己的申请（职责分离）")
        if task.assignee_id is not None:
            if task.assignee_id != actor_id:
                raise PermissionDeniedError("这条审批任务不是分配给您的")
            return
        if task.role not in set(roles):
            raise PermissionDeniedError(f"这条审批任务需要 {task.role} 角色")

        # #9（2026-12-22 审查）：部门级任务按**任务角色自身**算范围。
        # 之前用账号的全部角色算 —— 只要兼职一个全局角色（PROCUREMENT/ADMIN/…），
        # `sees_all` 就为真，别的部门的 DEPT_MANAGER/DEPT_HEAD 任务也能批掉：
        # 兼职不该改变"部门级角色只管本部门树"这条边界。
        # 全局角色的任务仍按全部角色算（行为不变）。
        scope_roles: Sequence[str] = (
            [task.role] if task.role in DEPARTMENT_SCOPED_ROLES else roles
        )
        scope = await self._scope_for(
            actor_id=actor_id, roles=scope_roles, department_id=department_id
        )
        if scope.sees_all:
            return
        if scope.only_self:
            # 只看得到自己的单子的人，不该持有别人的审批任务
            raise PermissionDeniedError("这条审批任务不在您的部门范围内")
        if request.department_id not in scope.department_ids:
            raise PermissionDeniedError(
                "这条审批任务属于其它部门（部门级角色只能审本部门及其子部门的单子）"
            )

    async def _request_of(self, request_id: uuid.UUID, actor_id: uuid.UUID) -> Any:
        """这条申请的记录（职责分离判定与部门范围判定都要它）。

        审批模块按**全公司**范围读它（`_any_scope`）：能走到这一步的人已经是
        "任务指向他"，读申请的**行级可见范围**是另一条正交的规则 ——
        是否允许他动这个任务由 `_assert_can_act` 判定，不在这里重复。
        """
        request = await self._requests.get_request(
            request_id, scope=await self._any_scope(), actor_id=actor_id
        )
        if request is None:  # pragma: no cover - 任务有外键指向申请
            raise NotFoundError("申请不存在")
        return request

    async def _after_decision(
        self, *, flow: Any, step_order: int, actor_id: uuid.UUID
    ) -> dict[str, Any]:
        """一次通过之后：判该级是否完成；完成则推进指针或收尾。

        | mode | 该级完成条件 |
        | `SINGLE` | 该级下**任意一个**任务已通过 |
        | `ALL` | 该级下**全部**任务都已通过 |

        ⚠️ 判定用的是 `step_statuses`（**强制从库里读**），不是对象上的 `.status`。
        `decide` 是 bulk UPDATE 且 `synchronize_session=False`，会话里已加载的对象
        不会被刷新 —— 读对象的话，"刚通过的那条"仍是 `PENDING`，于是这一步永远判"还没完"、
        指针永不推进，而且**不报任何错**（实测踩过，与 M5 回读旧对象是同一类问题）。

        ⚠️ **还要先在流那一行取锁**（`lock_flow_for_update`）。原因：
        "这一级是否完成"依赖**别人的**任务状态，而每个请求一个会话，默认隔离级别下
        看不到别的事务尚未提交的改动 —— 两个人同时通过同一级的两个会签任务时，
        A 看到 B 是 PENDING、B 看到 A 是 PENDING，两边都判"没完成"，谁都不推进。
        取锁后同一条流上的判定串行化，后到的那个负责推进。
        """
        # 锁住这条流：从这一刻起，"判定 + 推进"是一个串行的临界区
        locked_step = await self._approvals.lock_flow_for_update(flow.id)
        if locked_step is None:  # pragma: no cover - 流一定存在
            raise NotFoundError("审批流不存在")

        statuses = await self._approvals.step_statuses(
            flow_id=flow.id, step_order=step_order
        )
        if any(status == TASK_PENDING for _, status in statuses):
            # 这一级还没完（会签里有人没点），什么都不做
            return {
                "approved": True,
                "flow_status": flow.status,
                "request_status": RequestStatus.IN_APPROVAL.value,
                "step_completed": False,
            }

        # 该级完成 → 找下一个还有任务的级
        next_step = await self._next_step_order(flow=flow, after=step_order)
        if next_step is None:
            # 所有级都完成了 → 收尾
            completed = await self._approvals.complete_flow(
                flow_id=flow.id,
                status=FLOW_APPROVED,
                # 用**加锁读回来的**当前级做条件更新（不是内存里那份可能过期的）
                expected_step_order=locked_step,
            )
            if not completed:
                raise ConflictError("审批流已被并发处理，审批未完成，请刷新后重试")
            await self._push_request_status(
                request_id=flow.request_id,
                actor_id=actor_id,
                target=RequestStatus.SOURCING,
                event_type=APPROVAL_COMPLETED,
                payload={"steps": sorted({step for step, _ in statuses})},
            )
            return {
                "approved": True,
                "flow_status": FLOW_APPROVED,
                "request_status": RequestStatus.SOURCING.value,
                "step_completed": True,
            }

        # 推进"当前级"：**条件更新**（在锁的保护下，这里应当总能成功）
        moved = await self._approvals.advance_step(
            flow_id=flow.id,
            expected_step_order=locked_step,
            next_step_order=next_step,
        )
        return {
            "approved": True,
            "flow_status": flow.status,
            "request_status": RequestStatus.IN_APPROVAL.value,
            "step_completed": True,
            "current_step_order": next_step if moved else locked_step,
            "advanced": moved,
        }

    async def _next_step_order(self, *, flow: Any, after: int) -> int | None:
        """下一个还有任务、且尚未全部结束的级。

        用**任务表**反推而不是用策略快照：快照是"当时的依据"，
        而真正要走的级是建任务时定下来的那几级。
        同样只读状态列（原因见 `_after_decision` 的说明）。
        """
        statuses = await self._approvals.step_statuses(flow_id=flow.id)
        candidates = sorted({step for step, _ in statuses if step > after})
        for step in candidates:
            if any(
                status == TASK_PENDING
                for current, status in statuses
                if current == step
            ):
                return step
        return None

    async def _release_reservation(
        self, *, request_id: uuid.UUID, budget_id: uuid.UUID | None
    ) -> int:
        """释放这笔申请还占着的预算预留（M7）。

        与 `PurchaseCoordinator._release_reservation` 同一套口径：
        金额取**流水算出来的**还占着多少，`budget_id` 为 NULL（M7 之前的历史单据）则跳过。
        """
        if budget_id is None or self._budgets is None:
            return 0
        outstanding = await self._budgets.reserved_fen(request_id)
        if outstanding <= 0:
            return 0
        released = await self._budgets.release(
            budget_id=budget_id, request_id=request_id, amount_fen=outstanding
        )
        if not released:
            raise ConflictError("预算释放失败：预留状态与流水不一致，请人工核对")
        return outstanding

    async def _push_request_status(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        target: RequestStatus,
        event_type: str,
        payload: Mapping[str, Any],
    ) -> PurchaseRequestView:
        """由审批模块推进主单状态，并写事件。**返回推进后的主单**（调用方要用它的 `budget_id`）。

        边界很清楚：**审批模块不直接改主单的其它字段**，只推进状态 + 写事件。
        将来加"补充式驳回"这类流程时，两层不会互相纠缠。

        条件更新用"当前状态必须是 IN_APPROVAL" + 主单自己的 version：
        审批通过和申请人撤回可能同时发生，谁先到谁生效，另一个 0 行受影响。
        """
        request = await self._requests.get_request(
            request_id, scope=await self._any_scope(), actor_id=actor_id
        )
        if request is None:  # pragma: no cover
            raise NotFoundError("申请不存在")
        if request.status != RequestStatus.IN_APPROVAL.value:
            raise ConflictError(
                f"申请当前状态是 {request.status}，不能推进到 {target.value}"
            )

        moved = await self._requests.transition_status(
            request_id=request_id,
            expected_version=request.version,
            from_status=RequestStatus.IN_APPROVAL.value,
            to_status=target.value,
            # `closed_at` 只表达「这张单子结束了」：驳回是终态所以写；
            # 审批通过进 SOURCING 是流程的**继续**，写了会让“关闭时间”失真
            #（真正归档在 settlement.close 里写真实时间）。
            extra={"closed_at": datetime.now(UTC)}
            if target is RequestStatus.REJECTED
            else {},
        )
        if not moved:
            raise ConflictError("申请状态已被其他人改变，请刷新后重试")

        event = await self._events.append(
            request_id=request_id,
            event_type=event_type,
            actor_id=actor_id,
            from_status=RequestStatus.IN_APPROVAL.value,
            to_status=target.value,
            payload=dict(payload),
        )
        await self._refresh_deviation_projection(event)
        # 返回的是**条件更新之前读到的**那一份：`budget_id` 不在本次变更的字段里，
        # 所以它仍然是当前值（`transition_status` 只改状态、版本与 `closed_at`）。
        return request

    @staticmethod
    async def _any_scope() -> RequestScope:
        """审批模块读申请时用"全公司"范围。

        为什么可以这样：能走到这一层的调用者，要么是**该级的审批人**
        （`_assert_can_act` 已校验角色/指派），要么是**申请人本人**
        （进度查询由边界层按申请可见范围校验）。
        审批动作的可见性由**任务**决定，而不是由申请的行级范围决定 ——
        采购专员本来就该看得到全公司的单子。
        """
        return RequestScope(sees_all=True)
