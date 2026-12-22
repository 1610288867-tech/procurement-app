"""审批用例（M6）：建链、待办、认领、通过、驳回、进度。

事务边界在这一层（仓库只 `flush()`），业务判断在 `domain/`。

============================ 这个文件里最要紧的三件事 ============================
**1. 建链时就把"没人能审"挡在门外。**
   解析出 0 个候选人 → 422，并说清是哪一级缺人。
   这一条比什么都重要：它把"申请提交成功后永久卡死、没有任何提示"
   变成"提交时就报错、立刻能修"。

**2. "轮到谁"只有一个事实来源**：`approval_flows.current_step_order`。
   待办查询要按它过滤，决定接口也要按它校验（不匹配 → 403）。
   任务状态里**没有**"未轮到"这一档 —— 同一件事存两处必然漂移。

**3. 推进指针必须条件更新。**
   两人同时通过同一级的两个会签任务时，"先读再写"会把指针推两格、**跳过一整级**，
   而那一级的审批人永远等不到待办，也不会有人发现。
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from app.application.coordinators.approval_actions import ApprovalActionOpsMixin
from app.application.coordinators.approval_core import ApprovalOpsCore
from app.application.ports import (
    ApprovalRepositoryPort,
    ApprovalTaskView,
    BudgetLedgerPort,
    CatalogRepositoryPort,
    PurchaseRepositoryPort,
    RequestEventRepositoryPort,
    UnitOfWork,
    UserDirectoryPort,
)
from app.domain.approval_engine import (
    MAX_ALL_SIGNERS_PER_STEP,
    ApprovalStep,
    exclude_requester,
    resolve_approval_chain,
)
from app.domain.decision import (
    DECISION_ENGINE_VERSION,
    POLICY_SNAPSHOT_SCHEMA_VERSION,
    decision_output,
)
from app.domain.enums import (
    MODE_ALL,
    MODE_SINGLE,
    RequestStatus,
)
from app.domain.org import ancestor_ids, descendant_ids, parent_map
from app.domain.permissions import RequestScope, resolve_request_scope
from app.errors import BusinessError
from app.infrastructure.repositories.decision_repo import DecisionRepository

#: 需要"按申请人部门（含子部门）"解析候选人的角色。
#: 其余角色（采购 / 财务 / GM）职责本身就跨部门，全局找人。
_DEPARTMENT_SCOPED_ROLES = frozenset({"DEPT_MANAGER", "DEPT_HEAD"})

@dataclass(frozen=True)
class ApprovalStepPlan:
    """一级审批的只读计划：正式建链与提交前预演共用同一份判定。

    `tasks` 保持 `_plan_tasks` 原本生成的任务字典形状 —— 也就是说，
    “计划里的任务”和“正式要建的任务”不能是两套口径。
    """

    step: ApprovalStep
    candidate_count: int
    eligible_count: int
    selected_count: int
    assignee_ids: tuple[str, ...]
    tasks: list[dict[str, Any]]

    @property
    def planned_task_count(self) -> int:
        return len(self.tasks)


class ApprovalCoordinator(ApprovalActionOpsMixin, ApprovalOpsCore):
    def __init__(
        self,
        *,
        approvals: ApprovalRepositoryPort,
        requests: PurchaseRepositoryPort,
        events: RequestEventRepositoryPort,
        users: UserDirectoryPort,
        catalog: CatalogRepositoryPort,
        uow: UnitOfWork,
        budgets: BudgetLedgerPort | None = None,
        clauses: Any | None = None,
        decisions: DecisionRepository | None = None,
        deviation_refresher: Callable[[Any], Awaitable[Any]] | None = None,
    ) -> None:
        self._approvals = approvals
        self._requests = requests
        self._events = events
        self._users = users
        self._catalog = catalog
        self._uow = uow
        # 预算账本（M7）：驳回要释放预留 —— 与"主单变 REJECTED"同一个事务。
        self._budgets = budgets
        self._clauses = clauses
        self._decisions = decisions
        self._deviation_refresher = deviation_refresher

    # ================================================================ 建链（提交时）

    async def build_chain(
        self,
        *,
        request_id: uuid.UUID,
        requester_id: uuid.UUID,
        department_id: uuid.UUID,
        category_id: uuid.UUID,
        amount_fen: int,
        urgency: str,
        policy: Mapping[str, Any],
        policy_version: int,
        actor_id: uuid.UUID,
        input_snapshot: Mapping[str, Any] | None = None,
    ) -> tuple[Any, Sequence[ApprovalTaskView]]:
        """按策略算出审批链，建 1 条流 + N 条任务，并写事件。

        **不 commit** —— 它必须和"主单状态推进到 IN_APPROVAL"在同一个事务里
        （见 `PurchaseCoordinator.submit`）。任何一步失败都要整体回滚，
        否则会出现"状态已进审批中，但审批链没建出来"这种卡死的单子。
        """
        historical_policy, clause_snapshots = await self._resolve_clause_history(policy)
        context = {
            "amount_fen": amount_fen,
            "urgency": urgency,
            "framework_contract": False,  # 第一版没有框架协议字段，见策略里的开关
            "department_id": str(department_id),
            "category_id": str(category_id),
            "requester_id": str(requester_id),
        }
        chain = resolve_approval_chain(historical_policy, context)
        if not chain:
            raise BusinessError(
                "这份审批策略算出的审批链为空（没有任何一级需要审批）",
                status_code=422,
                code="EMPTY_APPROVAL_CHAIN",
            )

        # ---- 先解析每一级的候选人，解析不出来就整体拒绝（规则 3 + SoD）----
        planned = await self._plan_tasks(
            chain=chain, department_id=department_id, requester_id=requester_id
        )
        task_specs = [task for plan in planned for task in plan.tasks]
        selection_snapshot = [
            {
                "step_order": int(plan.step.order),
                "role": str(plan.step.role),
                "mode": str(plan.step.mode),
                "eligible_count": int(plan.eligible_count),
                "selected_count": int(plan.selected_count),
                "assignee_ids": list(plan.assignee_ids),
            }
            for plan in planned
        ]

        flow = await self._approvals.create_flow(
            request_id=request_id,
            # 建流时把"当前级"设成第一级 —— 从这一刻起它就是唯一事实来源
            current_step_order=chain[0].order,
            policy_snapshot=historical_policy,
            policy_version=policy_version,
            selection_snapshot=selection_snapshot,
        )
        tasks = await self._approvals.add_tasks(
            flow_id=flow.id, request_id=request_id, tasks=task_specs
        )

        if self._decisions is not None:
            await self._decisions.create(
                request_id=request_id,
                policy_version=policy_version,
                engine_version=DECISION_ENGINE_VERSION,
                input_snapshot=dict(input_snapshot or context),
                policy_snapshot=historical_policy,
                policy_snapshot_schema_version=POLICY_SNAPSHOT_SCHEMA_VERSION,
                clause_snapshots=clause_snapshots,
                output_chain=decision_output(chain),
            )

        event = await self._events.append(
            request_id=request_id,
            event_type="APPROVAL_STARTED",
            actor_id=actor_id,
            # 语义是"审批链已生成"，**不是**状态变更 ——
            # `DRAFT → IN_APPROVAL` 那一条由提交自己写（先写，再建链，见 PurchaseCoordinator）。
            # 这里再写一遍同样的迁移会让时间线出现两条一模一样的"提交"。
            from_status=RequestStatus.IN_APPROVAL.value,
            to_status=RequestStatus.IN_APPROVAL.value,
            payload={
                "steps": [step.order for step in chain],
                "roles": [step.role for step in chain],
                "tasks": len(task_specs),
            },
        )
        await self._refresh_deviation_projection(event)
        return flow, tasks

    async def _refresh_deviation_projection(self, event: Any) -> None:
        """读模型刷新与业务事件同事务；失败会回滚整次业务推进。"""

        if self._deviation_refresher is not None:
            await self._deviation_refresher(event)

    async def _resolve_clause_history(
        self, policy: Mapping[str, Any]
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """把策略里的条款锚点补成 `(key, version)`，并保存条款原件。

        实现在模块级 `resolve_clause_history`：品类策略**保存时**也走这同一份
        （见 `catalog.update_approval_policy`）—— "保存能过" ⇒ "条款不变时提交必过"。
        """
        return await resolve_clause_history(self._clauses, policy)

    async def plan_chain(
        self,
        *,
        category_id: uuid.UUID,
        department_id: uuid.UUID,
        requester_id: uuid.UUID,
        amount_fen: int,
        urgency: str,
        policy: Mapping[str, Any],
        policy_version: int,
    ) -> tuple[int, list[ApprovalStepPlan]]:
        """只读解析品类策略与每级候选人；不建流、不建任务、不写事件。

        与 `build_chain` 共享 `resolve_approval_chain` + `_plan_tasks`。
        这里抛出的仍是 `BusinessError`：预演聚合层负责把它变成 `issues`，
        而正式提交路径必须继续把异常抛给事务回滚。

        与提交同一份条款解析（`_resolve_clause_history`）：不解析的话，
        "条款没生效/版本不存在"的策略在预演里畅通、正式提交才 422 ——
        预演给管理员的绿灯就是假的。
        """
        historical_policy, _ = await self._resolve_clause_history(policy)
        context = {
            "amount_fen": amount_fen,
            "urgency": urgency,
            "framework_contract": False,
            "department_id": str(department_id),
            "category_id": str(category_id),
            "requester_id": str(requester_id),
        }
        chain = resolve_approval_chain(historical_policy, context)
        if not chain:
            raise BusinessError(
                "这份审批策略算出的审批链为空（没有任何一级需要审批）",
                status_code=422,
                code="EMPTY_APPROVAL_CHAIN",
            )
        plans = await self._plan_tasks(
            chain=chain, department_id=department_id, requester_id=requester_id
        )
        return policy_version, plans

    async def _plan_tasks(
        self,
        *,
        chain: Sequence[ApprovalStep],
        department_id: uuid.UUID,
        requester_id: uuid.UUID,
    ) -> list[ApprovalStepPlan]:
        """为每一级解析候选人，并把"要建几条任务、分给谁"先算出来。

        | mode | 建几条 | assignee_id |
        | `SINGLE`（或签） | **1 条** | NULL —— 谁先认领谁审 |
        | `ALL`（会签） | **N 条**（N = 合格人数） | 建的时候就预分配 |

        会签不能抢单："所有人都要通过"和"谁抢到算谁的"在语义上互斥。

        ============================ 两步过滤，顺序不能换 ============================
        1. **先按角色解析候选人**（`DEPT_*` 限申请人部门及其上级，其余全局）；
        2. **再把提交人自己剔除**（职责分离：请购与审批必须分离）。

        第 2 步**必须在"有没有人"这个判断之前做**：否则部门只有 1 个主管时，
        他自提的申请会生成一条"他自己审自己"的任务，而且看着完全正常。
        """
        planned: list[ApprovalStepPlan] = []
        department_scope = await self._department_upward_scope(department_id)

        for step in chain:
            if step.role in _DEPARTMENT_SCOPED_ROLES:
                everyone = await self._users.find_by_role(
                    step.role, department_ids=department_scope
                )
            else:
                everyone = await self._users.find_by_role(step.role)

            # ★ 职责分离：提交人不得审批自己的申请（Oracle 的 skip 语义）
            candidates = exclude_requester(everyone, requester_id)

            where = (
                "申请人所在部门及其上级部门"
                if step.role in _DEPARTMENT_SCOPED_ROLES
                else "全公司"
            )
            if not candidates:
                # 分两种情况报错，因为**用户该怎么做**完全不同：
                if everyone:
                    # 有人，但唯一的那个人就是提交人自己 → 让他知道是"回避"规则拦的，
                    # 而不是"没人配这个角色"。
                    raise BusinessError(
                        f"审批链第 order={step.order} 级（{step.role}）在{where}范围里"
                        "只有申请人自己符合条件 —— 申请人不能审批自己的申请，"
                        "请由他人提交，或先为该角色增加其他审批人",
                        status_code=422,
                        code="SELF_APPROVAL_NOT_ALLOWED",
                    )
                # 规则 3：这一级压根没人可审 → 直接 422，说清是哪一级。
                # 生成"没人能审"的任务 = 单据永久卡死且无人知情。
                raise BusinessError(
                    f"审批链第 order={step.order} 级（{step.role}）在{where}范围里"
                    "没有任何可用审批人，申请无法提交",
                    status_code=422,
                    code="NO_APPROVER_FOR_STEP",
                )

            if step.mode == MODE_ALL:
                ordered = sorted(
                    candidates,
                    key=lambda candidate: (candidate.full_name, candidate.id),
                )[:MAX_ALL_SIGNERS_PER_STEP]
                tasks = [
                    {
                        "step_order": step.order,
                        "role": step.role,
                        "mode": MODE_ALL,
                        "assignee_id": candidate.id,
                        "clause_key": step.clause_key,
                        "clause_version": step.clause_version,
                    }
                    for candidate in ordered
                ]
                planned.append(
                    ApprovalStepPlan(
                        step=step,
                        candidate_count=len(candidates),
                        eligible_count=len(candidates),
                        selected_count=len(tasks),
                        assignee_ids=tuple(str(task["assignee_id"]) for task in tasks),
                        tasks=tasks,
                    )
                )
            else:
                tasks = [
                    {
                        "step_order": step.order,
                        "role": step.role,
                        "mode": MODE_SINGLE,
                        "assignee_id": None,
                        "clause_key": step.clause_key,
                        "clause_version": step.clause_version,
                    }
                ]
                planned.append(
                    ApprovalStepPlan(step=step, candidate_count=len(candidates), eligible_count=len(candidates), selected_count=1, assignee_ids=(), tasks=tasks)
                )
        return planned

    async def _department_scope(self, department_id: uuid.UUID) -> set[uuid.UUID]:
        """申请人所在部门 + 全部子部门。

        子部门必须带上：后勤组挂在行政部下，行政部主管当然要能审后勤组的单子。
        少算了不会报错，只会让子部门的申请**没人看得到**。
        """
        departments = await self._catalog.list_departments(only_active=False)
        parents = parent_map((row.id, row.parent_id) for row in departments)
        return {department_id, *descendant_ids(department_id, parents)}

    async def _department_upward_scope(self, department_id: uuid.UUID) -> set[uuid.UUID]:
        """申请人所在部门 + 全部上级部门 —— **建链候选范围**（仅 `DEPT_*` 角色）。

        ============================ 为什么与 `_department_scope` 方向相反 ============================
        部门级角色在「建链」与「办事」两处的判据必须严格一致，否则要么建不出链、
        要么建出了办不了。办事判据（`_assert_can_act` → `resolve_request_scope`）是
        **审批人向下**：申请部门须落在审批人部门的子树内。它的等价逆命题就是
        **候选人在申请部门及其祖先链上** —— 所以建链范围必须向上展开。

        之前建链向下（本部门+子部门）：申请人在后勤组、主管角色挂在行政部时，
        建链直接 422 `NO_APPROVER_FOR_STEP`；而同样的任务若已存在，行政部主管
        恰恰是能办理的人 —— 建链与办事判据正好相反（父子部门场景实测）。
        """
        departments = await self._catalog.list_departments(only_active=False)
        parents = parent_map((row.id, row.parent_id) for row in departments)
        return {department_id, *ancestor_ids(department_id, parents)}

    async def _scope_for(
        self,
        *,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
    ) -> RequestScope:
        """算出一个审批人的**申请可见范围**（含子部门）。

        与 `PurchaseCoordinator._scope_for` 同源、同判据（都走
        `domain/permissions.resolve_request_scope`）——
        审批动作的可见范围必须和申请列表一致，否则会出现
        "列表里看不到、待办里却能批"这种自相矛盾的组合。

        只有 DEPARTMENT 档才需要查部门树；另外两档（全公司 / 只看自己）
        用不上，多查一次就是白花一次往返。
        """
        base = resolve_request_scope(
            roles, actor_id=actor_id, department_id=department_id
        )
        if base.sees_all or department_id is None:
            return base
        return RequestScope(department_ids=frozenset(await self._department_scope(department_id)))


async def resolve_clause_history(
    clauses: Any, policy: Mapping[str, Any]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """把策略里的条款锚点补成 `(key, version)`，并取出条款原件快照。

    提交建链与**品类策略保存**（`catalog.update_approval_policy` / `create_category`）
    走这同一份解析 —— "保存能过" ⇒ "条款不变时提交必过"，两处各写一套必然漂移。

    口径：
        声明了 `clause_version` → 该 (key, version) 必须存在（锚定历史版本合法）；
        没声明 → 必须有**现行生效版**（提交时自动解析到它）。
        不额外要求"当前仍在生效窗口内"：否则改一个阈值也要被迫升级条款版本。

    `clauses` 为 None（未装配条款仓库的调用方，如部分测试装配）时原样返回浅拷贝。
    """
    if clauses is None:
        return deepcopy(dict(policy)), []

    anchors: set[tuple[str, int]] = set()
    keyed_steps: list[dict[str, Any]] = []
    for source in [*policy.get("steps", []), policy.get("urgency_extra_step")]:
        if not isinstance(source, Mapping):
            continue
        clause_key = source.get("clause_key")
        if not isinstance(clause_key, str) or not clause_key:
            continue
        version = source.get("clause_version")
        if isinstance(version, int) and not isinstance(version, bool) and version > 0:
            anchors.add((clause_key, version))
            keyed_steps.append({**source, "clause_version": version})
        else:
            keyed_steps.append({**source, "clause_version": None})

    snapshots_by_pair: dict[tuple[str, int], dict[str, Any]] = {}
    active_by_key: dict[str, Any] = {}
    if anchors:
        for record in await clauses.list_for_anchors(sorted(anchors)):
            snapshots_by_pair[(record.clause_key, record.version)] = _clause_snapshot(record)
    for record in await clauses.list_active():
        active_by_key[record.clause_key] = record
        # 现行版同时备好快照：未声明版本的步骤按口径自动锚到它（"未声明须有
        # 现行版"）。快照表只装显式 anchors 的话，自动解析分支在下面的
        # 快照查找里必 422 —— 口径说该过的路径过不去（B 组④漏了用例，
        # 回归没抓到，实测踩到）。setdefault：显式锚定的快照优先。
        snapshots_by_pair.setdefault(
            (record.clause_key, int(record.version)), _clause_snapshot(record)
        )

    enriched = deepcopy(dict(policy))
    # 每一级**实际落进 enriched 的** (key, version) 都要留快照 ——
    # 包括"未声明版本、按现行版自动解析"的那些。第一版用 keyed_steps
    # 反推 `used`，而 keyed_steps 里自动解析的条目是 None，
    # 于是快照漏存、决策回放对不上当时引用的条款原文。
    resolved_pairs: set[tuple[str, int]] = set()
    for source in keyed_steps:
        key = str(source["clause_key"])
        version = source.get("clause_version")
        if version is None:
            active = active_by_key.get(key)
            if active is None:
                raise BusinessError(
                    f"审批策略绑定的条款 {key} 没有生效版本（无法锚定到制度原文）",
                    status_code=422,
                    code="CLAUSE_ANCHOR_NOT_FOUND",
                )
            version = int(active.version)
        pair = (key, int(version))
        if pair not in snapshots_by_pair:
            raise BusinessError(
                f"审批策略绑定的条款 {key} 第 {version} 版不存在",
                status_code=422,
                code="CLAUSE_ANCHOR_NOT_FOUND",
            )
        resolved_pairs.add(pair)

        for target in [*enriched.get("steps", [])]:
            if isinstance(target, Mapping) and target.get("clause_key") == key:
                declared = target.get("clause_version")
                if declared is None:
                    enriched_step = dict(target)
                    enriched_step["clause_version"] = int(version)
                    index = enriched["steps"].index(target)
                    enriched["steps"][index] = enriched_step
        urgency = enriched.get("urgency_extra_step")
        if (
            isinstance(urgency, Mapping)
            and urgency.get("clause_key") == key
            and urgency.get("clause_version") is None
        ):
            enriched["urgency_extra_step"] = {
                **urgency,
                "clause_version": int(version),
            }

    used = sorted(resolved_pairs)
    return enriched, [snapshots_by_pair[pair] for pair in used]


def _clause_snapshot(record: Any) -> dict[str, Any]:
    return {
        "clause_id": str(record.id),
        "clause_key": str(record.clause_key),
        "version": int(record.version),
        "requirement": record.requirement,
        "source_quote": record.source_quote,
        "condition": dict(record.condition or {}),
        "required_roles": [str(role) for role in (record.required_roles or [])],
        "effective_from": record.effective_from.isoformat(),
        "effective_to": record.effective_to.isoformat() if record.effective_to else None,
    }
