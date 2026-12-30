"""采购申请用例（M5）：草稿、明细、提交、撤回、丢弃、终止、时间线。

事务边界在这一层（仓库只 `flush()`），业务判断在 `domain/`。

============================ 三个反复出现的关键词 ============================
**可见范围**：每次读写主单都要先算出 `RequestScope` 并交给仓库 ——
范围外一律当"不存在"（404），不是 403。

**条件更新**：状态推进与改草稿都走 `version + status` 一起进 WHERE 的条件更新，
受影响行数为 0 就是 409。绝不"先查再比再写"。

**幂等**：提交、撤回这类"重复执行会改变结果"的动作必须带 `Idempotency-Key`；
同一个 key 重放返回上次响应，同键不同载荷 409。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from app.application.coordinators.attachments import AttachmentOpsMixin
from app.application.coordinators.purchase_requests import PurchaseRequestOpsMixin

if TYPE_CHECKING:  # 只在类型检查时导入，避免两个协调者互相 import 成环
    from app.application.coordinators.approval import ApprovalCoordinator

from app.application.coordinators.purchase_core import (
    SCOPE_TERMINATE_CONFIRM,
    SCOPE_TERMINATE_REQUEST,
    SCOPE_WITHDRAW,
    _now,
)
from app.application.idempotency import IdempotencyCoordinator
from app.application.ports import (
    AttachmentRepositoryPort,
    BudgetLedgerPort,
    CatalogRepositoryPort,
    ObjectStorePort,
    PurchaseItemView,
    PurchaseRepositoryPort,
    PurchaseRequestView,
    QuotationRepositoryPort,
    RequestEventRepositoryPort,
    UnitOfWork,
)
from app.domain import events as event_types
from app.domain.attachments import (
    ImageDecoder,
)
from app.domain.budget_policy import (
    BudgetError,
    check_reservable,
    resolve_budget_year,
)
from app.domain.enums import RequestStatus
from app.domain.org import descendant_ids, parent_map
from app.domain.permissions import (
    RequestScope,
    resolve_request_scope,
)
from app.domain.purchase import (
    LineDraft,
    PurchaseError,
    check_submittable,
    parse_lines,
    validate_form_data,
)
from app.domain.state_machine import allowed_targets, can_transition
from app.errors import (
    BusinessError,
    ConflictError,
    NotFoundError,
)
from app.infrastructure.repositories.budget_repo import BudgetRepository
from app.infrastructure.repositories.catalog_repo import CatalogRepository
from app.infrastructure.repositories.event_repo import RequestEventRepository
from app.infrastructure.repositories.purchase_repo import PurchaseRepository


class PurchaseCoordinator(AttachmentOpsMixin, PurchaseRequestOpsMixin):
    def __init__(
        self,
        *,
        requests: PurchaseRepositoryPort,
        events: RequestEventRepositoryPort,
        catalog: CatalogRepositoryPort,
        idempotency: IdempotencyCoordinator,
        uow: UnitOfWork,
        budgets: BudgetLedgerPort | None = None,
        approval: ApprovalCoordinator | None = None,
        attachments: AttachmentRepositoryPort | None = None,
        objects: ObjectStorePort | None = None,
        image_decoder: ImageDecoder | None = None,
        new_session: Callable[[], Any] | None = None,
        quotations: QuotationRepositoryPort | None = None,
    ) -> None:
        self._requests = requests
        self._events = events
        self._catalog = catalog
        self._idempotency = idempotency
        self._uow = uow
        # 预算账本（M7）。提交时预留、撤回时释放，都与状态推进**同一个事务**。
        self._budgets = budgets
        # 审批链在**提交**时建。用可选参数注入而不是直接 import：
        # 两个协调者若互相构造就会绕成环，而这里只是"提交时需要它做一件事"。
        self._approval = approval
        # 附件（M9）。`objects` 是磁盘那一侧，`image_decoder` 是 Pillow 那一侧 ——
        # 三个都是可选注入，这样"M9 之前的用例"构造协调者时不用管它们。
        self._attachments = attachments
        self._objects = objects
        self._image_decoder = image_decoder
        # 比价仓库（口径①，2026-12-22）：附件列表 / 下载 / 时间线要按
        # "是否被报价行引用"过滤报价底牌，判据数据从它来。
        # 可选注入；未装配时退化为仅按附件 kind 判定（见 attachments mixin）。
        self._quotations = quotations
        #: 开新会话的能力（回读主单要用）。由边界层注入
        #: （实现见 `infrastructure/runtime.py`）。
        #:
        #: **为什么是注入而不是 import**：用例层不该认识"会话工厂"这种东西。
        #: 更实际的是可替换性 —— 测试、脚本、只读账号都能给不同的实现。
        #: 没注入时**报错而不是静默退回模块单例**：静默退回会让"装配漏了"
        #: 表现成"回读偶尔读到旧状态"，而那正是当初踩过的坑。
        self._new_session = new_session

    # ------------------------------------------------------------------ 可见范围

    async def _scope_for(
        self, *, actor_id: uuid.UUID, roles: Sequence[str], department_id: uuid.UUID | None
    ) -> RequestScope:
        """算出这次查询的可见范围（含子部门）。

        只有 DEPARTMENT 档才需要查部门树 —— 另外两档（全公司 / 只看自己）
        用不上，多查一次就是白花一次往返。
        """
        if resolve_request_scope(
            roles, actor_id=actor_id, department_id=department_id
        ).sees_all or department_id is None:
            return resolve_request_scope(
                roles, actor_id=actor_id, department_id=department_id
            )

        departments = await self._catalog.list_departments(only_active=False)
        parents = parent_map((row.id, row.parent_id) for row in departments)
        return resolve_request_scope(
            roles,
            actor_id=actor_id,
            department_id=department_id,
            sub_department_ids=descendant_ids(department_id, parents),
        )

    # ------------------------------------------------------------------ 草稿

    async def withdraw(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        department_id: uuid.UUID | None,
        roles: Sequence[str],
        expected_version: int,
        idempotency_key: str,
    ) -> Any:
        async def work() -> dict[str, Any]:
            return await self._do_transition(
                request_id=request_id,
                actor_id=actor_id,
                roles=roles,
                department_id=department_id,
                expected_version=expected_version,
                target=RequestStatus.WITHDRAWN,
                event_type=event_types.REQUEST_WITHDRAWN,
                require_items=False,
                commit=False,
            )

        result = await self._idempotency.run_atomic(
            actor_id=actor_id,
            scope=SCOPE_WITHDRAW,
            key=idempotency_key,
            payload={"request_id": str(request_id), "version": expected_version},
            work=work,
            dump=lambda value: value,
        )
        return result.value

    async def discard(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        department_id: uuid.UUID | None,
        roles: Sequence[str],
        expected_version: int,
    ) -> PurchaseRequestView:
        """丢弃草稿。不改变金额、不涉及并发抢占，所以不要求幂等键。"""
        await self._require_own_draft(
            request_id=request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )
        moved = await self._requests.transition_status(
            request_id=request_id,
            expected_version=expected_version,
            from_status=RequestStatus.DRAFT.value,
            to_status=RequestStatus.DISCARDED.value,
        )
        if not moved:
            raise ConflictError("版本已过期，或该申请已经不是草稿")

        await self._events.append(
            request_id=request_id,
            event_type=event_types.REQUEST_DISCARDED,
            actor_id=actor_id,
            from_status=RequestStatus.DRAFT.value,
            to_status=RequestStatus.DISCARDED.value,
        )
        await self._uow.commit()
        return await self._reload(request_id, actor_id=actor_id, roles=roles,
                                  department_id=department_id)

    # ------------------------------------------------------ 终止（口径⑤，2026-12-21）

    async def request_termination(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
        reason: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """发起终止（第一步，采购）：在 SOURCING / AWARDED 的申请上挂起终止意愿。

        **只写事件、不改状态**：终止是"采购发起 + 财务确认"的两步操作，
        发起这一半不动主单 —— 状态还在 SOURCING / AWARDED，
        比价、定标、下单入口由各自的现有状态闸继续把守；
        真正关单的是财务确认那一步（`confirm_termination`）。

        重复发起由事件存在性挡住（409）：没有"撤销发起"的操作，
        挂起中的终止意愿只有财务确认这一个出口。
        """
        normalized = reason.strip()
        if not normalized:
            raise BusinessError(
                "发起终止必须写明理由（进入审计时间线，供财务确认时参考）",
                status_code=422,
                code="TERMINATION_REASON_REQUIRED",
            )

        async def work() -> dict[str, Any]:
            return await self._do_request_termination(
                request_id=request_id,
                actor_id=actor_id,
                roles=roles,
                department_id=department_id,
                reason=normalized,
            )

        result = await self._idempotency.run_atomic(
            actor_id=actor_id,
            scope=SCOPE_TERMINATE_REQUEST,
            key=idempotency_key,
            payload={"request_id": str(request_id), "reason": normalized},
            work=work,
            dump=lambda value: value,
        )
        return result.value

    async def _do_request_termination(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
        reason: str,
    ) -> dict[str, Any]:
        # 先锁主单行再判状态：与定标同一把锁，发起终止与并发定标不会交错。
        # `lock_request` 自带可见范围过滤 —— 范围外返回 None，翻译成 404。
        record = await self._requests.lock_request(
            request_id,
            scope=await self._scope_for(
                actor_id=actor_id, roles=roles, department_id=department_id
            ),
            actor_id=actor_id,
        )
        if record is None:
            raise NotFoundError(f"采购申请不存在：{request_id}")
        # 状态闸用状态机判定（唯一来源）：只有能走到 TERMINATED 的状态可以发起。
        if not can_transition(record.status, RequestStatus.TERMINATED.value):
            raise ConflictError(
                f"当前状态是 {record.status}，不能发起终止"
                "（只有询价中或已定标的申请可以终止）"
            )
        timeline = await self._events.list_for_request(request_id)
        if any(
            event.event_type == event_types.REQUEST_TERMINATION_REQUESTED
            for event in timeline
        ):
            raise ConflictError(
                "这张申请已经有一笔待财务确认的终止发起，不能重复发起"
            )

        await self._events.append(
            request_id=request_id,
            event_type=event_types.REQUEST_TERMINATION_REQUESTED,
            actor_id=actor_id,
            from_status=record.status,
            to_status=record.status,
            payload={"reason": reason, "amount_fen": int(record.amount_total)},
        )
        # 主单没动，锁后读到的这份记录就是当前事实，直接转 dict 返回。
        return _request_to_dict(record)

    async def confirm_termination(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
        expected_version: int,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """确认终止（第二步，财务）：状态推进到 TERMINATED 并释放预算预留。

        释放与状态推进在**同一个事务**里（run_atomic 与 COMPLETED 一起提交）：
        绝不出现"状态已 TERMINATED、钱还占着"的坏账 —— 与撤回释放预留同一套口径，
        释放金额取**流水算出来的**还占着多少（`_release_reservation`）。
        """
        async def work() -> dict[str, Any]:
            return await self._do_confirm_termination(
                request_id=request_id,
                actor_id=actor_id,
                roles=roles,
                department_id=department_id,
                expected_version=expected_version,
            )

        result = await self._idempotency.run_atomic(
            actor_id=actor_id,
            scope=SCOPE_TERMINATE_CONFIRM,
            key=idempotency_key,
            payload={"request_id": str(request_id), "version": expected_version},
            work=work,
            dump=lambda value: value,
        )
        return result.value

    async def _do_confirm_termination(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
        expected_version: int,
    ) -> dict[str, Any]:
        record = await self._requests.lock_request(
            request_id,
            scope=await self._scope_for(
                actor_id=actor_id, roles=roles, department_id=department_id
            ),
            actor_id=actor_id,
        )
        if record is None:
            raise NotFoundError(f"采购申请不存在：{request_id}")
        current = record.status
        if not can_transition(current, RequestStatus.TERMINATED.value):
            raise ConflictError(
                f"当前状态是 {current}，不能确认终止"
                "（只有询价中或已定标的申请可以终止；已终止的申请是终态）"
            )
        # 两步操作的第二步不能跳过第一步：必须存在采购的发起事件。
        # 锁内读：并发发起若在等待同一把锁，提交后这里读到的是最新事实。
        timeline = await self._events.list_for_request(request_id)
        if not any(
            event.event_type == event_types.REQUEST_TERMINATION_REQUESTED
            for event in timeline
        ):
            raise ConflictError(
                "这张申请还没有采购发起的终止记录，财务不能直接确认终止"
            )

        moved = await self._requests.transition_status(
            request_id=request_id,
            expected_version=expected_version,
            from_status=current,
            to_status=RequestStatus.TERMINATED.value,
            extra={"closed_at": _now()},
        )
        if not moved:
            raise ConflictError("版本已过期，或状态已被其他人改变，请刷新后重试")

        released = await self._release_reservation(
            request_id=request_id, budget_id=record.budget_id
        )

        await self._events.append(
            request_id=request_id,
            event_type=event_types.REQUEST_TERMINATED,
            actor_id=actor_id,
            from_status=current,
            to_status=RequestStatus.TERMINATED.value,
            payload={"amount_fen": int(record.amount_total), "released_fen": released},
        )
        # H-006 原子路径：业务未提交，只能在当前会话里 populate_existing 回读
        # （条件更新是 bulk UPDATE，不刷新身份映射里的旧对象）；提交由 run_atomic 统一做。
        view = await self._reload(
            request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
            same_session=True,
        )
        return _request_to_dict(view)

    # ------------------------------------------------------------------ 内部

    async def _do_transition(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
        expected_version: int,
        target: RequestStatus,
        event_type: str,
        require_items: bool,
        commit: bool = True,
    ) -> dict[str, Any]:
        """一次状态推进的全部动作。

        顺序很讲究：
          0. 先做**授权检查**（owner 校验）—— 可见但不是自己的申请直接 403：
             提交/撤回是「处置自己的申请」，不是任何可见者的权力；
          1. 再做**状态机检查**（转移合不合法）—— 不合法直接 409，别去动数据库
          2. 再做**业务前置检查**（明细、金额）—— 提交前的最后一道闸
          3. 最后才是条件更新；受影响行数为 0 = 版本过期或状态不对 → 409

        2026-12-04 P1 修复：此前没有第 0 步，可见范围大的角色（如 FINANCE）
        能提交/撤回**别人的**申请——预演 403、正式 200，两套语义分裂。
        「_reload」的范围读取负责 404（范围外不暴露存在性），这里负责 403。
        """
        record = await self._reload(
            request_id, actor_id=actor_id, roles=roles, department_id=department_id
        )
        if record.requester_id != actor_id:
            raise BusinessError(
                "只能操作自己提交的申请",
                status_code=403,
                code="FORBIDDEN",
            )
        current = record.status

        if not can_transition(current, target.value):
            raise ConflictError(
                f"当前状态是 {current}，不能变成 {target.value}"
                f"（可去的状态：{sorted(item.value for item in allowed_targets(current))}）"
            )

        submission_items: Sequence[PurchaseItemView] = []
        if require_items:
            submission_items = await self._requests.list_items(request_id)
            await self._validate_submission(record=record, items=submission_items)

        extra: dict[str, Any] = {}
        budget: Any = None
        if target is RequestStatus.IN_APPROVAL:
            extra["submitted_at"] = _now()
            # ---- M7：提交时**认领**预算（此后这张单子占的就是这一条，不再改）----
            budget = await self._claim_budget(record=record)
            extra["budget_id"] = budget.id
        if target in {RequestStatus.WITHDRAWN, RequestStatus.DISCARDED}:
            extra["closed_at"] = _now()

        moved = await self._requests.transition_status(
            request_id=request_id,
            expected_version=expected_version,
            from_status=current,
            to_status=target.value,
            extra=extra,
        )
        if not moved:
            raise ConflictError("版本已过期，或状态已被其他人改变，请刷新后重试")

        await self._events.append(
            request_id=request_id,
            event_type=event_type,
            actor_id=actor_id,
            from_status=current,
            to_status=target.value,
            payload={"amount_fen": record.amount_total},
        )

        # ---- M7：提交时在**同一个事务里**预留预算（条件更新 + RESERVE 流水）----
        # 顺序无关紧要，但"同一事务"是硬要求：预留失败（预算不足 422）时，
        # 状态推进、事件、审批链都必须一起回滚 —— 否则会出现
        # "状态已进审批中、钱却没占住"这种查不出来的坏账。
        if target is RequestStatus.IN_APPROVAL and budget is not None:
            await self._reserve_budget(
                request_id=request_id,
                amount_fen=record.amount_total,
                budget=budget,
            )

        # ---- M6：提交时在**同一个事务里**建审批流与任务 ----
        # 顺序要紧：状态先推进到 IN_APPROVAL，再按品类策略建链。
        # 建链失败（例如某一级没人可审）会让整个事务回滚 —— 状态也一起退回去，
        # 不会留下"状态已进审批中、但没人能审"的卡死单据。
        if target is RequestStatus.IN_APPROVAL and self._approval is not None:
            input_snapshot = {
                "request_id": str(record.id),
                "code": record.code,
                "title": record.title,
                "reason": record.reason,
                "amount_fen": int(record.amount_total),
                "urgency": record.urgency,
                "framework_contract": False,
                "department_id": str(record.department_id),
                "category_id": str(record.category_id),
                "requester_id": str(record.requester_id),
                "form_data": dict(record.form_data or {}),
                "needed_on": record.needed_on.isoformat() if record.needed_on else None,
                "items": [
                    {
                        "name": item.name,
                        "spec": item.spec,
                        "quantity": int(item.quantity),
                        "unit": item.unit,
                        "unit_price_fen": int(item.unit_price),
                        "amount_fen": int(item.amount),
                    }
                    for item in submission_items
                ],
            }
            await self._build_approval_chain(
                request_id=request_id,
                requester_id=record.requester_id,
                department_id=record.department_id,
                category_id=record.category_id,
                amount_fen=record.amount_total,
                urgency=record.urgency,
                actor_id=actor_id,
                input_snapshot=input_snapshot,
            )

        # ---- 撤回时终止打开的审批链（同事务）：PENDING 任务不能再留在待办里。
        if target is RequestStatus.WITHDRAWN and self._approval is not None:
            await self._approval.cancel_open_flow(request_id=request_id)

        # ---- M7：撤回时释放预留（驳回那条在审批模块，见 ApprovalCoordinator.reject）----
        if target is RequestStatus.WITHDRAWN:
            await self._release_reservation(
                request_id=request_id, budget_id=record.budget_id
            )

        # commit=True：普通路径。状态、事件、审批链先提交，再用新会话回读；
        # 幂等层随后把响应回填到占位行（另一个事务，见 application/idempotency.py）。
        # commit=False：H-006 原子路径。**不提交**，在同会话里用 populate_existing
        # 回读自己刚写的值；提交由 run_atomic 与 COMPLETED 一起做。
        if commit:
            await self._uow.commit()
        view = await self._reload(
            request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
            same_session=not commit,
        )
        return _request_to_dict(view)

    async def _validate_submission_items(
        self, *, record: PurchaseRequestView, items: Sequence[PurchaseItemView]
    ) -> list[LineDraft]:
        """正式提交与预演共用的明细校验；金额仍以服务端保存的记录为准。"""
        if not items:
            raise BusinessError(
                "申请没有任何明细，不能提交",
                status_code=422,
                code="NOT_SUBMITTABLE",
            )
        lines = parse_lines(
            [
                {
                    "name": item.name,
                    "spec": item.spec,
                    "quantity": item.quantity,
                    "unit": item.unit,
                    "unit_price_fen": item.unit_price,
                }
                for item in items
            ]
        )
        try:
            check_submittable(
                status=record.status,
                lines=lines,
                amount_total_fen=record.amount_total,
            )
        except PurchaseError as exc:
            raise BusinessError(str(exc), status_code=422, code="NOT_SUBMITTABLE") from exc
        return lines

    async def _validate_submission(
        self, *, record: PurchaseRequestView, items: Sequence[PurchaseItemView]
    ) -> Any:
        """正式提交与预演共用的完整校验：明细、启用品类和动态表单。"""
        await self._validate_submission_items(record=record, items=items)
        category = await self._active_category(record.category_id)
        try:
            validate_form_data(category.form_schema, record.form_data)
        except PurchaseError as exc:
            code = (
                "EXPECTED_DATE_MOVED"
                if "expected_date" in str(exc)
                else "INVALID_FORM_DATA"
            )
            raise BusinessError(str(exc), status_code=422, code=code) from exc
        return category

    # ------------------------------------------------------------------ 预算（M7）

    async def _claim_budget(self, *, record: PurchaseRequestView) -> Any:
        """提交时认领预算：**部门 × 品类 × 提交当年**。

        三个口径写在这里（业务规则第 1 条）：

        1. **年度取提交时刻所在年度**（UTC）—— 草稿可以跨年躺着，占额度的是"提交"这个动作；
        2. **找到就固定下来**（`budget_id` 随状态推进一起写进主单），此后部门/品类再变也不改，
           这样"这笔申请当初占的是哪条预算"是事实而不是推断；
        3. **找不到 = 计划外 → 直接 422**（2026-10-03 定稿）。没配预算就没有控制依据，
           放行等于把"计划外采购"变成一条无人知晓的通道；与"超预算"同一个处置：
           先配 / 调预算，再由申请人重新提交。
        """
        assert self._budgets is not None
        year = resolve_budget_year(_now())
        budget = await self._budgets.find_budget(
            department_id=record.department_id,
            category_id=record.category_id,
            year=year,
        )
        if budget is None:
            category = await self._catalog.get_category(record.category_id)
            label = category.name if category is not None else str(record.category_id)
            raise BusinessError(
                f"{year} 年度「{label}」还没有预算，无法提交："
                "请先由管理员或财务配置这条预算，再重新提交"
                "（预算外采购应先履行预算调整程序）",
                status_code=422,
                code="NO_BUDGET",
            )
        return budget

    async def _reserve_budget(
        self, *, request_id: uuid.UUID, amount_fen: int, budget: Any
    ) -> None:
        """预留：条件更新 + `RESERVE` 流水（都在 `BudgetRepository` 里）。

        ⚠️ **判定完全在数据库里。** 这里只在**失败之后**用纯函数把"还差多少"算成人话 ——
        顺序反过来（先算够不够、再决定扣不扣）在并发下必然超额占用，
        而且不会报任何错（业务规则第 1 条）。
        """
        assert self._budgets is not None
        reserved = await self._budgets.reserve(
            budget_id=budget.id, request_id=request_id, amount_fen=amount_fen
        )
        if reserved:
            return

        # 0 行受影响 = 守卫没过。**必须重新读一次库**再解释原因：
        # 并发失败的那一方手里的对象是"本次请求开始时"的快照（甚至可能是身份映射里的旧值），
        # 拿它算会得出"钱明明够"的结论，错误码就退化成一句含糊的冲突（实测撞到过 409）。
        snapshot = await self._budgets.snapshot(budget.id)
        if snapshot is None:
            raise ConflictError("预算已不存在，请刷新后重试")
        total, reserved_now, spent_now = snapshot
        try:
            check_reservable(
                amount_total=total,
                amount_reserved=reserved_now,
                amount_spent=spent_now,
                amount_fen=amount_fen,
            )
        except BudgetError as exc:
            raise BusinessError(
                f"{exc}（预算调整后请重新提交）",
                status_code=422,
                code="BUDGET_INSUFFICIENT",
            ) from exc
        # 纯函数按读到的数字算"够"，条件更新却说"没扣成" → 说明 0 行是别的原因
        raise ConflictError("预算预留失败，请刷新后重试")

    async def _release_reservation(
        self, *, request_id: uuid.UUID, budget_id: uuid.UUID | None
    ) -> int:
        """释放这笔申请**还占着**的预留（驳回 / 撤回各调一次），返回释放金额（分）。

        `budget_id` 为 NULL 说明这是 **M7 之前提交的历史单据**：当时没有预留，
        也就没有东西可释放 —— 跳过而不是报错，否则老单子一撤回就变成 500。

        金额取**流水算出来的**还占着多少（不是主单金额）：主单金额是"申请多少"，
        流水才是"账上是多少"，两者在将来支持部分付款时会分叉。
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
            # 预留与流水对不上：宁可让整个事务回滚并报出来，也不要静默留下坏账
            raise ConflictError("预算释放失败：预留状态与流水不一致，请人工核对")
        return outstanding

    # ------------------------------------------------------------------ 附件（M9）

    async def _build_approval_chain(
        self,
        *,
        request_id: uuid.UUID,
        requester_id: uuid.UUID,
        department_id: uuid.UUID,
        category_id: uuid.UUID,
        amount_fen: int,
        urgency: str,
        actor_id: uuid.UUID,
        input_snapshot: Mapping[str, Any] | None = None,
    ) -> None:
        """读品类策略（连同版本号）→ 建链。

        **`policy_snapshot` 存的是"提交那一刻的原件"**，不是品类 id：
        策略是会被改的，现查等于拿今天的规则解释三个月前的申请。
        """
        category = await self._catalog.get_category(category_id)
        if category is None:  # pragma: no cover - 建草稿时已校验过存在
            raise BusinessError(f"品类不存在：{category_id}", status_code=422)

        policy = category.approval_policy or {}
        assert self._approval is not None
        await self._approval.build_chain(
            request_id=request_id,
            requester_id=requester_id,
            department_id=department_id,
            category_id=category_id,
            amount_fen=amount_fen,
            urgency=urgency,
            policy=policy,
            policy_version=category.version,
            actor_id=actor_id,
            input_snapshot=input_snapshot,
        )

    async def _require_visible_and_owned(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
    ) -> PurchaseRequestView:
        """写操作共用的两道门：可见范围内（否则 404）+ 是自己的申请（否则 403）。

        "不是自己的"给 403 而不是 404：这张单子他**本来就看得见**
        （部门主管能看见本部门的单子），只是不许改 —— 两种语义要分清。
        状态闸（是否 DRAFT / 是否审批中）由调用方叠加，这里不判状态。
        """
        scope = await self._scope_for(
            actor_id=actor_id, roles=roles, department_id=department_id
        )
        record = await self._requests.get_request(
            request_id, scope=scope, actor_id=actor_id
        )
        if record is None:
            raise NotFoundError(f"采购申请不存在：{request_id}")
        if record.requester_id != actor_id:
            raise BusinessError(
                "只能修改自己提交的申请",
                status_code=403,
                code="FORBIDDEN",
            )
        return record

    async def _require_own_draft(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
    ) -> PurchaseRequestView:
        """写草稿前的三道门：可见范围（404）+ 本人（403）+ 草稿态（409）。"""
        record = await self._require_visible_and_owned(
            request_id=request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )
        if record.status != RequestStatus.DRAFT.value:
            raise ConflictError(
                f"只有草稿可以修改，当前状态是 {record.status}"
            )
        return record

    async def _reload(
        self,
        request_id: uuid.UUID,
        *,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
        same_session: bool = False,
    ) -> PurchaseRequestView:
        """回读主单——**默认用一个全新的会话**。

        `same_session=True` 是 H-006 原子幂等路径的例外：此时业务还没提交，
        新会话看不到写入；只能在当前会话里用 `populate_existing` 覆盖身份映射后回读。
        它**不改变**默认路径，默认仍走新会话（理由见下面整段说明）。


        为什么不在当前会话里查：条件更新/批量 UPDATE **不会**刷新会话中已经加载的对象，
        而 `expire_on_commit=False`（异步下必须这么设）又不会在提交时让它过期。
        于是"提交成功、响应里却还是 DRAFT"这种假象就会出现 —— 实测踩过。

        在旧的 `expire_all()` 方案上还踩了第二个坑：异步会话里惰性刷新会抛
        `MissingGreenlet`，而它被 503 处理器当成了"数据库不可用"。
        新开会话最直接：它没有任何缓存，读到的必然是已提交的真实状态。

        ⚠️ `new_session` 是**注入**的（实现见 `infrastructure/runtime.py`）。
        没注入就报错，**不退回模块单例** —— 静默退回会让"装配漏了"表现成
        "回读偶尔读到旧状态"，而这恰恰是这段代码存在的理由。
        """
        if same_session:
            record, _, _ = await self.get_request_detail(
                request_id=request_id,
                actor_id=actor_id,
                roles=roles,
                department_id=department_id,
                populate_existing=True,
            )
            return record

        if self._new_session is None:
            raise RuntimeError(
                "回读主单需要新会话，但构造 PurchaseCoordinator 时没有注入 new_session —— "
                "检查装配处（见 app/infrastructure/runtime.py）"
            )
        async with self._new_session() as session:
            reader = PurchaseCoordinator(
                requests=PurchaseRepository(session),
                events=RequestEventRepository(session),
                catalog=CatalogRepository(session),
                idempotency=self._idempotency,
                uow=session,
                budgets=BudgetRepository(session),
                # 把同一个能力传下去：嵌套的 reader 将来若也要回读，不该再缺它
                new_session=self._new_session,
            )
            record, _, _ = await reader.get_request_detail(
                request_id=request_id,
                actor_id=actor_id,
                roles=roles,
                department_id=department_id,
            )
            # 把对象从会话里"摘"出来：会话一关，未过期的属性就取不到了。
            # 这里读的都是标量列，`expunge` 之后照样能用。
            session.expunge(record)
            return record


def _request_to_dict(record: PurchaseRequestView) -> dict[str, Any]:
    """把主单转成可 JSON 序列化的 dict。

    这是**幂等重放时存下来、之后原样返回**的东西，所以字段名必须与边界层
    `RequestOut` 的**字段名**一致（不是它的响应别名）——
    重放回来的 dict 走的是模型校验，键名对不上就会 500，
    而那恰恰是幂等最该正常工作的时候（第一次超时、客户端重试）。

    单位仍然是「分」：字典里的 `amount_total` 就是分，
    带 `_fen` 的是**响应**里的名字（给外部调用方看的）。
    """
    return {
        "id": str(record.id),
        "code": record.code,
        "requester_id": str(record.requester_id),
        "department_id": str(record.department_id),
        "category_id": str(record.category_id),
        "title": record.title,
        "reason": record.reason,
        "amount_total": record.amount_total,
        "urgency": record.urgency,
        "status": record.status,
        "version": record.version,
        "form_data": record.form_data,
        "needed_on": record.needed_on.isoformat() if record.needed_on else None,
        "created_at": record.created_at.isoformat(),
        "updated_at": record.updated_at.isoformat(),
        "submitted_at": record.submitted_at.isoformat() if record.submitted_at else None,
        "closed_at": record.closed_at.isoformat() if record.closed_at else None,
    }
