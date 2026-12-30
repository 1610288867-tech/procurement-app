"""采购申请的草稿、明细、查询、提交预演与提交用例。

状态推进、撤回和预算释放仍由 `purchase.py` 的主协调者承接；
本 mixin 只处理“提交前/提交时的申请内容与预演”。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping, Sequence
from datetime import date
from types import SimpleNamespace
from typing import Any

from app.application.coordinators.purchase_core import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    SCOPE_CREATE_DRAFT,
    SCOPE_SUBMIT,
    PurchaseOpsCore,
    _now,
)
from app.application.ports import (
    PurchaseItemView,
    PurchaseRequestView,
    RequestEventView,
)
from app.domain import events as event_types
from app.domain.budget_policy import (
    available_fen,
)
from app.domain.enums import RequestStatus
from app.domain.events import requester_visible_event
from app.domain.permissions import sees_commercial_details
from app.domain.purchase import (
    PATCHABLE_FIELDS,
    PurchaseError,
    parse_lines,
    parse_needed_on,
    parse_urgency,
    validate_form_data,
)
from app.errors import (
    BusinessError,
    ConflictError,
    NotFoundError,
)


class PurchaseRequestOpsMixin(PurchaseOpsCore):
    async def create_draft(
        self,
        *,
        actor_id: uuid.UUID,
        department_id: uuid.UUID | None,
        category_id: uuid.UUID,
        title: str,
        reason: str | None,
        urgency: Any,
        form_data: Mapping[str, Any] | None,
        needed_on: date | str | None = None,
        commit: bool = True,
    ) -> PurchaseRequestView:
        """建草稿。

        `commit=False` 只给原子幂等路径用（H-006）：写入停在 flush，
        由 `run_atomic` 与 `COMPLETED` 一次提交；默认 `True` 行为不变。

        `department_id` 取**登录用户所属部门**，不接受客户端指定 ——
        否则申请人可以挑一个"审批更松"的部门来提自己的单子。
        """
        if department_id is None:
            # 文案要同时说得通"保存草稿"与"提交"两个动作 —— 它们都会走到这里，
            # 而只说"无法提交"会让只想存草稿的人困惑（实测被用户抓到过）。
            raise BusinessError(
                "当前账号没有所属部门，无法创建采购申请",
                status_code=422,
                code="NO_DEPARTMENT",
            )
        category = await self._active_category(category_id)

        cleaned_title = title.strip()
        if not cleaned_title:
            raise BusinessError("标题不能为空", status_code=422, code="INVALID_REQUEST")
        try:
            cleaned_form = validate_form_data(category.form_schema, form_data)
        except PurchaseError as exc:
            code = (
                "EXPECTED_DATE_MOVED"
                if "expected_date" in str(exc)
                else "INVALID_FORM_DATA"
            )
            raise BusinessError(
                str(exc), status_code=422, code=code
            ) from exc

        record = await self._requests.create_request(
            requester_id=actor_id,
            department_id=department_id,
            category_id=category_id,
            title=cleaned_title,
            reason=(reason or "").strip() or None,
            urgency=parse_urgency(urgency),
            form_data=cleaned_form,
            needed_on=parse_needed_on(needed_on),
        )
        await self._events.append(
            request_id=record.id,
            event_type=event_types.REQUEST_CREATED,
            actor_id=actor_id,
            to_status=RequestStatus.DRAFT.value,
            payload={"code": record.code, "title": record.title},
        )
        if commit:
            await self._uow.commit()
        return record

    async def list_requests(
        self,
        *,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
        status: str | None = None,
        limit: int = DEFAULT_PAGE_SIZE,
        offset: int = 0,
    ) -> tuple[Sequence[PurchaseRequestView], int]:
        scope = await self._scope_for(
            actor_id=actor_id, roles=roles, department_id=department_id
        )
        if status is not None and status not in {item.value for item in RequestStatus}:
            raise BusinessError(
                f"状态只能是 {' / '.join(item.value for item in RequestStatus)}",
                status_code=422,
                code="INVALID_STATUS",
            )
        page_size = max(1, min(limit, MAX_PAGE_SIZE))
        return await self._requests.list_requests(
            scope=scope,
            actor_id=actor_id,
            status=status,
            limit=page_size,
            offset=max(0, offset),
        )

    async def list_categories_for_agent(self) -> Sequence[Any]:
        """给 Agent 的品类目录：只含启用品类和表单结构，不含审批策略。"""
        return await self._catalog.list_categories(only_active=True)

    async def get_category(self, category_id: uuid.UUID) -> Any:
        """Agent 预检用；只返回启用品类，且不暴露审批策略。"""
        category = await self._catalog.get_category(category_id)
        return category if category is not None and category.active else None

    async def _active_category(self, category_id: uuid.UUID) -> Any:
        category = await self.get_category(category_id)
        if category is None:
            raise BusinessError(
                f"品类不存在或已停用：{category_id}",
                status_code=422,
                code="CATEGORY_NOT_FOUND",
            )
        return category

    async def get_request_detail(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
        populate_existing: bool = False,
    ) -> tuple[PurchaseRequestView, Sequence[PurchaseItemView], Sequence[RequestEventView]]:
        """取一张单子 + 明细 + 时间线。

        可见范围外的 id 一律 404：**不告诉调用方"这东西存在"**。

        `populate_existing=True` 给 H-006 的原子提交路径用：同会话里刚做完条件更新，
        必须让查询覆盖身份映射里的旧对象，否则回读到的是提交前的状态。
        """
        scope = await self._scope_for(
            actor_id=actor_id, roles=roles, department_id=department_id
        )
        record = await self._requests.get_request(
            request_id, scope=scope, actor_id=actor_id, populate_existing=populate_existing
        )
        if record is None:
            raise NotFoundError(f"采购申请不存在：{request_id}")
        items = await self._requests.list_items(request_id)
        timeline = self._timeline_for(
            roles,
            await self._events.list_for_request(request_id),
            quotation_attachment_ids=await self._requester_quotation_ids(
                roles, request_id
            ),
        )
        return record, items, timeline

    async def get_request_detail_by_code(
        self,
        *,
        code: str,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
    ) -> tuple[PurchaseRequestView, Sequence[PurchaseItemView], Sequence[RequestEventView]]:
        """按**单据编号**取一张单子（给 Agent 工具用；人说的是单号而不是 UUID）。

        与 `get_request_detail` 走**同一套可见范围**：范围外一律 404，
        与 HTTP 接口的行为完全一致 —— 因为"能不能看"这件事只有一个出处
        （`resolve_request_scope`），工具不新开一条判断路径。
        """
        scope = await self._scope_for(
            actor_id=actor_id, roles=roles, department_id=department_id
        )
        record = await self._requests.get_request_by_code(
            code, scope=scope, actor_id=actor_id
        )
        if record is None:
            raise NotFoundError(f"采购申请不存在，或你没有权限查看：{code}")
        items = await self._requests.list_items(record.id)
        timeline = self._timeline_for(
            roles,
            await self._events.list_for_request(record.id),
            quotation_attachment_ids=await self._requester_quotation_ids(
                roles, record.id
            ),
        )
        return record, items, timeline

    async def _requester_quotation_ids(
        self, roles: Sequence[str], request_id: uuid.UUID
    ) -> list[Any]:
        """非商业角色才需要报价附件判据数据（商业角色原样，不多查一次）。"""
        if sees_commercial_details(roles):
            return []
        return await self.quotation_attachment_ids(request_id)

    @staticmethod
    def _timeline_for(
        roles: Sequence[str],
        timeline: Sequence[RequestEventView],
        quotation_attachment_ids: Sequence[Any] = (),
    ) -> Sequence[RequestEventView]:
        """按**申请人的信息口径**过滤时间线（口径①，同源唯一实现）。

        商业角色（采购/财务/GM/管理员）原样返回；其余角色走
        `events.requester_visible_event`：各家报价整条剔除、定标事件裁掉
        理由与各家报价，报价附件的 `ATTACHMENT_*` 事件整条剔除。
        申请详情、独立 timeline 端点与 Agent 工具
        （`get_purchase_request*`）都经 `get_request_detail*` 走到这里 ——
        一处收口，旁路不存在。
        """
        if sees_commercial_details(roles):
            return timeline
        filtered: list[RequestEventView] = []
        for event in timeline:
            keep, payload = requester_visible_event(
                event.event_type,
                dict(event.payload or {}),
                quotation_attachment_ids=quotation_attachment_ids,
            )
            if not keep:
                continue
            if payload != event.payload:
                # 只裁了字段的重建一份只读视图（**不改 ORM 对象**：
                # payload 是 JSON 列，改它会被当成脏数据写回库）
                filtered.append(
                    SimpleNamespace(
                        id=event.id,
                        request_id=event.request_id,
                        event_type=event.event_type,
                        from_status=event.from_status,
                        to_status=event.to_status,
                        actor_id=event.actor_id,
                        created_at=event.created_at,
                        payload=payload,
                    )
                )
            else:
                filtered.append(event)
        return filtered

    async def patch_draft(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        department_id: uuid.UUID | None,
        roles: Sequence[str],
        expected_version: int,
        changes: Mapping[str, Any],
    ) -> PurchaseRequestView:
        """改草稿。只允许改 `PATCHABLE_FIELDS` 里的字段。

        **`amount_total` 与 `status` 不在其中**：前者由明细算出来，
        后者只能经状态机改。接受它们等于给客户端开后门改账。
        """
        current = await self._require_own_draft(
            request_id=request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )

        unknown = set(changes) - PATCHABLE_FIELDS
        if unknown:
            raise BusinessError(
                f"不允许修改这些字段：{sorted(unknown)}"
                "（金额由明细算出，状态只能经提交/撤回/丢弃改变）",
                status_code=422,
                code="FIELD_NOT_PATCHABLE",
            )

        values: dict[str, Any] = {}
        for field, value in changes.items():
            if field == "urgency":
                values["urgency"] = parse_urgency(value)
            elif field == "title":
                cleaned = str(value or "").strip()
                if not cleaned:
                    raise BusinessError("标题不能为空", status_code=422, code="INVALID_REQUEST")
                values["title"] = cleaned
            elif field == "reason":
                values["reason"] = (str(value).strip() or None) if value is not None else None
            elif field == "category_id":
                values["category_id"] = value
            elif field == "form_data":
                continue
            else:
                values["needed_on"] = parse_needed_on(value)

        if {"category_id", "form_data"}.intersection(changes):
            target_category_id = changes.get("category_id", current.category_id)
            category = await self._active_category(target_category_id)
            target_form_data = changes.get("form_data", current.form_data)
            try:
                cleaned_form = validate_form_data(category.form_schema, target_form_data)
            except PurchaseError as exc:
                code = (
                    "EXPECTED_DATE_MOVED"
                    if "expected_date" in str(exc)
                    else "INVALID_FORM_DATA"
                )
                raise BusinessError(str(exc), status_code=422, code=code) from exc
            if "form_data" in changes:
                values["form_data"] = cleaned_form

        if not values:
            raise BusinessError("没有需要修改的字段", status_code=422, code="EMPTY_PATCH")

        updated = await self._requests.apply_draft_patch(
            request_id=request_id,
            expected_version=expected_version,
            changes=values,
        )
        if not updated:
            raise ConflictError("版本已过期，或该申请已经不是草稿")

        await self._events.append(
            request_id=request_id,
            event_type=event_types.REQUEST_UPDATED,
            actor_id=actor_id,
            from_status=RequestStatus.DRAFT.value,
            to_status=RequestStatus.DRAFT.value,
            payload={"fields": sorted(values)},
        )
        await self._uow.commit()
        return await self._reload(request_id, actor_id=actor_id, roles=roles,
                                  department_id=department_id)

    async def save_draft(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        department_id: uuid.UUID | None,
        roles: Sequence[str],
        expected_version: int,
        title: str,
        reason: str | None,
        urgency: Any,
        form_data: Mapping[str, Any] | None,
        needed_on: date | str | None,
        raw_items: Sequence[Mapping[str, Any]],
    ) -> PurchaseRequestView:
        """**一次请求**同时保存题面与明细（草稿合并接口，2026-12-22）。

        之前前端要按"先明细、后题面"发两个请求：两个 HTTP 之间任何一步失败
        都会留下"改了一半"的草稿（2026-12-21 为此专门调整过顺序，并在文案里
        承认半截可能）。合并接口把两步收进**同一个事务**：
        校验全部前置于第一次写入 —— 题面或明细任何一处不合法时什么都没写；
        两步条件更新任何一步 0 行受影响即 409 并整体回滚。
        顺序问题从根上消失，"先存哪个"不再是需要文档解释的事。
        """
        record = await self._require_own_draft(
            request_id=request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )
        cleaned_title = title.strip()
        if not cleaned_title:
            raise BusinessError("标题不能为空", status_code=422, code="INVALID_REQUEST")
        category = await self._active_category(record.category_id)
        try:
            cleaned_form = validate_form_data(category.form_schema, form_data)
        except PurchaseError as exc:
            code = (
                "EXPECTED_DATE_MOVED"
                if "expected_date" in str(exc)
                else "INVALID_FORM_DATA"
            )
            raise BusinessError(str(exc), status_code=422, code=code) from exc
        try:
            lines = parse_lines(raw_items)
        except PurchaseError as exc:
            raise BusinessError(str(exc), status_code=422, code="INVALID_ITEMS") from exc

        values: dict[str, Any] = {
            "title": cleaned_title,
            "reason": (reason or "").strip() or None,
            "urgency": parse_urgency(urgency),
            "form_data": cleaned_form,
            "needed_on": parse_needed_on(needed_on),
        }
        moved_items = await self._requests.replace_items(
            request_id=request_id,
            expected_version=expected_version,
            lines=lines,
        )
        if not moved_items:
            raise ConflictError("版本已过期，或该申请已经不是草稿")
        # replace_items 刚把版本 +1（同一事务内），题面用它的新版本做守卫
        updated = await self._requests.apply_draft_patch(
            request_id=request_id,
            expected_version=expected_version + 1,
            changes=values,
        )
        if not updated:  # pragma: no cover - 同事务内刚 +1，理论不可达
            raise ConflictError("版本已过期，或该申请已经不是草稿")

        await self._events.append(
            request_id=request_id,
            event_type=event_types.REQUEST_UPDATED,
            actor_id=actor_id,
            from_status=RequestStatus.DRAFT.value,
            to_status=RequestStatus.DRAFT.value,
            payload={"fields": sorted(values)},
        )
        await self._uow.commit()
        return await self._reload(request_id, actor_id=actor_id, roles=roles,
                                  department_id=department_id)

    async def replace_items(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        department_id: uuid.UUID | None,
        roles: Sequence[str],
        expected_version: int,
        raw_items: Sequence[Mapping[str, Any]],
    ) -> PurchaseRequestView:
        """覆盖式保存明细，并**重算 `amount_total`**。

        金额与明细在同一个事务里落库 —— 于是"明细加起来"和"题面金额"
        永远不会出现对不上的中间状态。
        """
        await self._require_own_draft(
            request_id=request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )

        # 明细校验失败 = 422（把 domain 的报错原样给用户，里面带行号）
        try:
            lines = parse_lines(raw_items)
        except PurchaseError as exc:
            raise BusinessError(str(exc), status_code=422, code="INVALID_ITEMS") from exc

        replaced = await self._requests.replace_items(
            request_id=request_id, expected_version=expected_version, lines=lines
        )
        if not replaced:
            raise ConflictError("版本已过期，或该申请已经不是草稿")

        # 刻意**不**为"换明细"写事件：事件流记的是**状态变更**与关键动作，
        # 草稿阶段反复改内容是常态，每次都记会把时间线淹掉。
        # 这也是 M5 验收"提交后时间线上出现两条事件"（创建 + 提交）的前提。
        await self._uow.commit()
        return await self._reload(request_id, actor_id=actor_id, roles=roles,
                                  department_id=department_id)

    # ------------------------------------------ 复制为新草稿（审查添加项 4）

    #: 可复制为新草稿的来源状态：全部是"需求已经结束"的终态。
    #: `TERMINATED`（口径⑤）与撤回/驳回/丢弃性质相同 —— 终止文案本身就
    #: 引导"如需采购请重新创建申请"，复制正是那条路的捷径。
    COPYABLE_STATUSES = frozenset(
        {
            RequestStatus.WITHDRAWN.value,
            RequestStatus.REJECTED.value,
            RequestStatus.DISCARDED.value,
            RequestStatus.TERMINATED.value,
        }
    )

    #: 标题列上限（`purchase_requests.title` 是 `String(200)`）。
    #: 复制要追加 `（副本）`，源标题必须给后缀留位置。
    TITLE_MAX_LENGTH = 200
    COPY_TITLE_SUFFIX = "（副本）"

    @classmethod
    def _copy_title(cls, source_title: str) -> str:
        """复制标题 = 源标题 + `（副本）`，总长按**字符**截到 200 以内。

        不截的话 200 字源标题一复制就溢出列宽，报出来的是 503
        "数据库不可用" —— 把容量超限伪装成基础设施故障。
        Python 字符串按 Unicode 码点切片，全角字符不会数错。
        """
        keep = cls.TITLE_MAX_LENGTH - len(cls.COPY_TITLE_SUFFIX)
        base = (source_title or "").strip()
        if len(base) > keep:
            base = base[:keep]
        return f"{base}{cls.COPY_TITLE_SUFFIX}"

    async def copy_as_draft(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        department_id: uuid.UUID | None,
        roles: Sequence[str],
    ) -> PurchaseRequestView:
        """从已结束的申请复制一张**新草稿**（审查添加项 4，2026-12-22）。

        只带入**需求本身**：品类、加急、题面（标题/说明/需求日期/动态表单）与明细。
        附件、时间线、审批链、预算归属都不带 —— 复制的是"要买什么"，
        不是"这张单子的历史"；新草稿的金额由明细重算，
        提交时照常走"认领当年预算"的闸（跨年复制占的是新提交年度的预算）。

        重复点几次就会有多张副本，这是**特性**不是缺陷：与"丢弃不幂等"同一条
        口径 —— 建草稿是可重复的安全动作，多出来的副本丢弃即可。
        """
        source = await self._require_visible_and_owned(
            request_id=request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )
        if source.status not in self.COPYABLE_STATUSES:
            raise ConflictError(
                f"当前状态是 {source.status}，"
                "只有已撤回/已驳回/已丢弃/已终止的申请可以复制为新草稿"
            )
        source_items = await self._requests.list_items(request_id)
        # 空明细（丢弃草稿可能没填明细）→ **422** 明确拒绝，不复制出一张空单
        #（口径 D6，2026-12-22 拍板）。原来会走 `parse_lines([])` 抛
        # 未注册的 PurchaseError → 500；空草稿该走"新建"而不是"复制"。
        if not source_items:
            raise BusinessError(
                "来源申请没有任何明细，无法复制为新草稿；请直接新建申请",
                status_code=422,
                code="COPY_SOURCE_EMPTY_ITEMS",
            )
        try:
            lines = parse_lines(
                [
                    {
                        "name": item.name,
                        "spec": item.spec,
                        "quantity": item.quantity,
                        "unit": item.unit,
                        "unit_price_fen": item.unit_price,
                    }
                    for item in source_items
                ]
            )
        except PurchaseError as exc:
            # 历史数据的明细不满足现行校验时给出 422，而不是把
            # PurchaseError 漏成 500（与提交/改明细的错误映射同一条约定）。
            raise BusinessError(str(exc), status_code=422, code="INVALID_REQUEST") from exc

        draft = await self.create_draft(
            actor_id=actor_id,
            department_id=department_id,
            category_id=source.category_id,
            title=self._copy_title(source.title),
            reason=source.reason,
            urgency=source.urgency,
            form_data=dict(source.form_data or {}),
            needed_on=source.needed_on,
            commit=False,
        )
        # 品类刚在 create_draft 里核过存在且启用；明细原样搬运，
        # 金额由 replace_items 重算（不信任来源单上的旧合计）。
        replaced = await self._requests.replace_items(
            request_id=draft.id,
            expected_version=draft.version,
            lines=lines,
        )
        if not replaced:  # pragma: no cover - 刚建的草稿必然可写
            raise ConflictError("复制明细失败，请重试")

        await self._events.append(
            request_id=draft.id,
            event_type=event_types.REQUEST_COPIED,
            actor_id=actor_id,
            from_status=RequestStatus.DRAFT.value,
            to_status=RequestStatus.DRAFT.value,
            payload={"source_id": str(source.id), "source_code": source.code},
        )
        await self._uow.commit()
        return await self._reload(
            draft.id, actor_id=actor_id, roles=roles, department_id=department_id
        )

    # ------------------------------------------------------------------ 状态推进

    async def create_draft_idempotent(
        self,
        *,
        actor_id: uuid.UUID,
        department_id: uuid.UUID | None,
        category_id: uuid.UUID,
        title: str,
        reason: str | None,
        needed_on: date | str | None = None,
        urgency: Any = "NORMAL",
        form_data: Mapping[str, Any] | None = None,
        items: Sequence[Mapping[str, Any]] | None = None,
        idempotency_key: str,
    ) -> tuple[str, str, bool]:
        """带幂等的建草稿（给"确认 Agent 提案"那条路用）。

        返回 `(request_id, code, replayed)` —— **刻意只返回这三个字符串/布尔**，
        而不是记录对象。理由：幂等协调者在重放时给回来的是 `dump()` 存下的**字典**、
        在首次执行时给的是**记录对象**，两种形状不同。
        把记录对象原样透出去，调用方就会在"第一次"和"重放"两条路上拿到不同的东西 ——
        而那种错**只在重放时出现**（平时测不到）。所以这里统一成"已经落到三样基本值"。

        ============================ 为什么必须幂等 ============================
        这是**人点按钮**触发的写操作：手抖点两下、网络重试、前端重复提交
        都会让它跑两次。而"建了两张一模一样的草稿"不会报错，
        只会让用户在某天发现列表里有两张一样的单 —— 那时已经没人记得为什么。

        幂等键由调用方给（确认端点用**确认令牌**：它由"谁 + 什么内容"算出来，
        天然唯一，重复确认必然同键）。

        载荷哈希只含这次请求的内容：**同键但内容不同 = 409**（与其它写操作一致），
        因为那说明"同一份提案被改过又提交了"，属于客户端行为异常，不能默默接受。
        """

        category = await self._active_category(category_id)
        try:
            validate_form_data(category.form_schema, form_data)
            lines = parse_lines(items or [])
        except PurchaseError as exc:
            raise BusinessError(
                str(exc), status_code=422, code="INVALID_DRAFT"
            ) from exc

        async def work() -> tuple[str, str]:
            record = await self.create_draft(
                actor_id=actor_id,
                department_id=department_id,
                category_id=category_id,
                title=title,
                reason=reason,
                urgency=urgency,
                form_data=form_data,
                needed_on=needed_on,
                commit=False,
            )
            if not await self._requests.replace_items(
                request_id=record.id,
                expected_version=record.version,
                lines=lines,
            ):
                raise ConflictError("创建草稿时明细写入失败，请重试")
            return str(record.id), record.code

        result = await self._idempotency.run_atomic(
            actor_id=actor_id,
            scope=SCOPE_CREATE_DRAFT,
            key=idempotency_key,
            payload={
                "title": title,
                "category_id": str(category_id),
                "reason": reason,
                "needed_on": needed_on.isoformat() if isinstance(needed_on, date) else needed_on,
                "urgency": urgency,
                "form_data": dict(form_data or {}),
                "items": [
                    json.loads(
                        json.dumps(
                            item,
                            ensure_ascii=False,
                            sort_keys=True,
                            separators=(",", ":"),
                        )
                    )
                    for item in (items or [])
                ],
            },
            work=work,
            # 存成 `[id, code]` 而不是字典：`dump` 的产物会进 JSONB，
            # 而 JSON 对象在重放时回来的**键序与类型**都可能与写入时不同
            # （这里其实只有一个字符串列表，规避了那个不确定性）。
            dump=lambda value: {"id": value[0], "code": value[1]},
        )
        value = result.value
        if isinstance(value, dict):  # 重放：拿回 dump 存下的字典
            return str(value["id"]), str(value["code"]), bool(result.replayed)
        # 首次执行：`value` 是 `work()` 返回的元组
        request_id, code = value
        return str(request_id), str(code), bool(result.replayed)

    async def submit(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        department_id: uuid.UUID | None,
        roles: Sequence[str],
        expected_version: int,
        idempotency_key: str,
    ) -> Any:
        """提交（**需要幂等键**）。

        重复提交是会改变结果的动作：没有幂等保护时，客户端重试就会
        第二次推进状态（在 M6 还会第二次生成审批链）。所以它必须包在幂等里。
        """

        async def work() -> dict[str, Any]:
            return await self._do_transition(
                request_id=request_id,
                actor_id=actor_id,
                roles=roles,
                department_id=department_id,
                expected_version=expected_version,
                target=RequestStatus.IN_APPROVAL,
                event_type=event_types.REQUEST_SUBMITTED,
                require_items=True,
                commit=False,
            )

        result = await self._idempotency.run_atomic(
            actor_id=actor_id,
            scope=SCOPE_SUBMIT,
            key=idempotency_key,
            # 载荷哈希只含"这次请求的内容"：同键但版本不同 = 不同载荷 → 409
            payload={"request_id": str(request_id), "version": expected_version},
            work=work,
            dump=lambda value: value,
        )
        return result.value

    async def submission_preview(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        department_id: uuid.UUID | None,
        roles: Sequence[str],
    ) -> dict[str, Any]:
        """草稿提交前只读预演；审批中只读回看，均不改变任何数据。

        权限复用 `_require_visible_and_owned`；审批计划与正式建链共用；
        预算只读快照，绝不调用 `reserve()`。任何“预演通过”都不是授权依据。
        """
        record = await self._require_visible_and_owned(
            request_id=request_id,
            actor_id=actor_id,
            roles=roles,
            department_id=department_id,
        )
        if record.status not in {
            RequestStatus.DRAFT.value,
            RequestStatus.IN_APPROVAL.value,
        }:
            raise ConflictError(f"只有草稿或审批中的申请可以只读预演，当前状态是 {record.status}")
        issues: list[dict[str, str]] = []

        def issue(area: str, exc: BusinessError) -> None:
            issues.append(
                {"area": area, "code": exc.code, "message": exc.message}
            )

        category = None
        if record.status == RequestStatus.IN_APPROVAL.value:
            category = await self._active_category(record.category_id)
            issues.append(
                {
                    "area": "REQUEST",
                    "code": "ALREADY_IN_APPROVAL",
                    "message": "申请已提交，当前仅只读回看审批计划，不能再次提交。",
                }
            )
        else:
            try:
                items = await self._requests.list_items(request_id)
                category = await self._validate_submission(record=record, items=items)
            except BusinessError as exc:
                issue("REQUEST", exc)

        policy_version = category.version if category is not None else 0
        approval_steps: list[dict[str, Any]] = []
        if self._approval is None:
            issues.append(
                {
                    "area": "APPROVAL",
                    "code": "APPROVAL_ENGINE_UNAVAILABLE",
                    "message": "审批引擎未装配，不能预演提交。",
                }
            )
        elif category is not None:
            try:
                policy_version, plans = await self._approval.plan_chain(
                    category_id=record.category_id,
                    department_id=record.department_id,
                    requester_id=record.requester_id,
                    amount_fen=record.amount_total,
                    urgency=record.urgency,
                    policy=category.approval_policy or {},
                    policy_version=category.version,
                )
                for plan in plans:
                    approval_steps.append(
                        {
                            "order": plan.step.order,
                            "role": plan.step.role,
                            "mode": plan.step.mode,
                            "source": plan.step.source,
                            "clause_key": plan.step.clause_key,
                            "clause_version": plan.step.clause_version,
                            "candidate_count": plan.candidate_count,
                            "eligible_count": plan.eligible_count,
                            "selected_count": plan.selected_count,
                            "planned_task_count": plan.planned_task_count,
                            "reason": (
                                "加急审批规则追加"
                                if plan.step.source == "URGENCY"
                                else "品类审批策略命中"
                            ),
                        }
                    )
            except BusinessError as exc:
                issue("APPROVAL", exc)

        budget_payload: dict[str, Any] | None = None
        if self._budgets is None:
            issues.append(
                {
                    "area": "BUDGET",
                    "code": "BUDGET_LEDGER_UNAVAILABLE",
                    "message": "预算账本未装配，不能预演提交。",
                }
            )
        else:
            try:
                budget = await self._claim_budget(record=record)
                snapshot = await self._budgets.snapshot(budget.id)
                if snapshot is None:
                    raise ConflictError("预算已不存在，请刷新后重试")
                total, reserved, spent = snapshot
                available = available_fen(
                    amount_total=total,
                    amount_reserved=reserved,
                    amount_spent=spent,
                )
                projected = available - record.amount_total
                budget_payload = {
                    "budget_id": budget.id,
                    "year": budget.year,
                    "total_fen": total,
                    "reserved_fen": reserved,
                    "spent_fen": spent,
                    "available_fen": available,
                    "required_fen": record.amount_total,
                    "projected_available_fen": projected,
                }
                if projected < 0:
                    issues.append(
                        {
                            "area": "BUDGET",
                            "code": "BUDGET_INSUFFICIENT",
                            "message": (
                                f"预算不足：可用 {available} 分，本次需要 "
                                f"{record.amount_total} 分（还差 {-projected} 分）。"
                                "正式提交仍由数据库条件更新判定。"
                            ),
                        }
                    )
            except BusinessError as exc:
                issue("BUDGET", exc)

        return {
            "request_id": record.id,
            "request_version": record.version,
            "previewed_at": _now(),
            "can_submit": not issues,
            "policy_version": policy_version,
            "approval_steps": approval_steps,
            "budget": budget_payload,
            "issues": issues,
        }
