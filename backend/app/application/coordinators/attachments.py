"""附件：上传 / 列表 / 打开 / 软删（原 purchase.py 逐字迁入，2026-12-02 拆分）。"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from app.application.coordinators.purchase_core import PurchaseOpsCore
from app.application.ports import (
    AttachmentView,
)
from app.domain.attachments import (
    AttachmentError,
    is_quotation_attachment,
    safe_kind,
    validate_upload,
)
from app.domain.enums import RequestStatus
from app.domain.events import ATTACHMENT_ADDED, ATTACHMENT_REMOVED
from app.domain.permissions import ROLE_ADMIN, sees_commercial_details
from app.errors import (
    BusinessError,
    NotFoundError,
    PermissionDeniedError,
)

#: 定标（AWARDED）起的各状态**不可再删除附件**（口径②，2026-12-21 拍板）：
#: 定标之后的附件是定价与验收的依据，事后抽走会让"当时凭什么这么定"无从核对。
#: 归档（CLOSED）也在此列 —— 归档后增删都不允许，与付款/退款同一道终态闸。
_NO_DELETE_AFTER_STATUSES = frozenset(
    {
        RequestStatus.AWARDED.value,
        RequestStatus.ORDERED.value,
        RequestStatus.RECEIVED.value,
        RequestStatus.INVOICED.value,
        RequestStatus.PAID.value,
        RequestStatus.CLOSED.value,
    }
)

#: 终态集合（2A.13，2026-12-22）：**增删都不允许**。撤回/驳回/丢弃/终止/归档
#: 的单子已经结束 —— 再往上挂附件是给"查无此事"的历史添乱，
#: 再删则毁掉"当时到底附了什么"的证据。原实现只拦 CLOSED，
#: 其余四个终态都能增删（审查 #20：范围比报告说的更大）。
_TERMINAL_STATUSES = frozenset(
    {
        RequestStatus.REJECTED.value,
        RequestStatus.WITHDRAWN.value,
        RequestStatus.DISCARDED.value,
        RequestStatus.TERMINATED.value,
        RequestStatus.CLOSED.value,
    }
)


class AttachmentOpsMixin(PurchaseOpsCore):
    async def upload_attachment(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
        filename: str | None,
        declared_type: str | None,
        content: bytes,
        kind: str | None = None,
    ) -> AttachmentView:
        """上传附件。六步校验的**第 1 步**在这里（要查库），其余五步在 domain 层。

        ============================ 第 1 步为什么是"可见范围"而不是"是不是我的" ============================
        附件挂在申请上，所以能不能传，取决于**能不能看到这张单子** —— 这与读详情
        用的是同一个判定（`get_request` 带 scope），也就不会出现"详情看不到、附件却能传"
        这种两个口径打架的情况。

        可见范围外一律 **404** 而不是 403：不告诉调用方"这张单子存在"
        （与全项目的越权语义一致，见 `boundaries/deps.py` 的文件头）。

        ============================ 磁盘与数据库的一致性 ============================
        顺序是：**先发键 → 再落盘 → 后写库**。任何一步失败都要把文件删掉：

            写库失败（回滚）  → 文件必须删，否则每次失败都留一个孤儿文件
            落盘失败          → 直接抛，库里什么都没有，无残留

        反过来（先写库再落盘）就会出现"库里有记录、文件不存在"——
        那种附件点下载必然 500，而且**没人知道有多少条**。
        """
        if self._attachments is None or self._objects is None:
            raise BusinessError(
                "附件功能未启用（未装配对象存储）", status_code=503, code="ATTACHMENT_DISABLED"
            )

        scope = await self._scope_for(
            actor_id=actor_id, roles=roles, department_id=department_id
        )
        record = await self._requests.get_request(
            request_id, scope=scope, actor_id=actor_id
        )
        if record is None:
            raise NotFoundError(f"采购申请不存在：{request_id}")
        # 2A.13（2026-12-22）：终态（撤回/驳回/丢弃/终止/归档）增删都不允许 ——
        # 与付款/退款同一道闸。AWARDED..PAID 仍可上传（合同/发票/回执是履约材料），
        # 只是删除受限（见 `_NO_DELETE_AFTER_STATUSES`）。
        if record.status in _TERMINAL_STATUSES:
            raise BusinessError(
                f"这张申请已是 {record.status}（终态），不能再上传附件",
                status_code=409,
                code=(
                    "ATTACHMENT_ARCHIVED_REQUEST"
                    if record.status == RequestStatus.CLOSED.value
                    else "ATTACHMENT_TERMINAL_REQUEST"
                ),
            )

        try:
            validated = validate_upload(
                filename=filename,
                declared_type=declared_type,
                content=content,
                decode_image=self._image_decoder,
            )
        except AttachmentError as exc:
            raise BusinessError(str(exc), status_code=422, code=exc.code) from exc

        # 先发键：这样"后面任何一步失败"时手里都有键可以把文件删掉
        storage_key = self._objects.new_key(validated.suffix)
        self._objects.save(content, validated.suffix, key=storage_key)

        try:
            attachment = await self._attachments.create(
                request_id=request_id,
                kind=safe_kind(kind),
                original_filename=(filename or "").strip(),
                content_type=validated.content_type,
                size_bytes=validated.size_bytes,
                sha256=validated.sha256,
                storage_key=storage_key,
                uploaded_by=actor_id,
            )
            # 时间线上记一笔：**不改变状态**（from/to 都是当前状态），
            # 只是让"这份报价单什么时候挂上来的"有据可查。
            # 注意它不会进审批链视图（那个读 approval_tasks，是另一套数据）。
            await self._events.append(
                request_id=request_id,
                event_type=ATTACHMENT_ADDED,
                actor_id=actor_id,
                from_status=record.status,
                to_status=record.status,
                payload={
                    "attachment_id": str(attachment.id),
                    "filename": attachment.original_filename,
                    "size_bytes": attachment.size_bytes,
                    "kind": attachment.kind,
                    # 图片尺寸只在这一刻算得出来（解码过），顺手记进事件快照。
                    # 不落库到 attachments：那是能重算的派生数据，存一份就多一处会漂移。
                    "image_size": list(validated.image_size) if validated.image_size else None,
                    # 类型是从扩展名补出来的吗？记下来，"为什么这份文件被判成 PNG"就有据可查。
                    "type_inferred": validated.type_inferred,
                },
            )
            await self._uow.commit()
        except Exception:
            # 库这一侧没成，磁盘上那份就是垃圾 —— 删掉再抛。
            # 删文件本身不抛异常（`delete` 返回 bool），免得把真实错误盖掉。
            self._objects.delete(storage_key)
            raise

        return attachment

    async def list_attachments(
        self,
        *,
        request_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
    ) -> Sequence[AttachmentView]:
        """某张申请的附件列表（新的在前）。可见范围外 → 404（与上传同一条判定）。"""
        if self._attachments is None:
            raise BusinessError(
                "附件功能未启用（未装配对象存储）", status_code=503, code="ATTACHMENT_DISABLED"
            )
        scope = await self._scope_for(
            actor_id=actor_id, roles=roles, department_id=department_id
        )
        if (
            await self._requests.get_request(request_id, scope=scope, actor_id=actor_id)
            is None
        ):
            raise NotFoundError(f"采购申请不存在：{request_id}")
        # 口径②（2026-12-21 拍板）：管理员保留**已删附件的只读入口** ——
        # 软删留了事件，但列表里看不到就等于"查无此件"，事后核对无从下手。
        # 管理员的响应里带 `deleted_at`（边界层模型），普通用户仍只见有效附件。
        if ROLE_ADMIN in set(roles):
            return await self._attachments.list_for_request_including_deleted(request_id)
        rows = await self._attachments.list_for_request(request_id)
        # 口径①（2026-12-22）：报价单是比价底牌，非商业角色看不到 ——
        # 与时间线 / 下载同一判据（`domain.attachments.is_quotation_attachment`）。
        if not sees_commercial_details(roles):
            quotation_ids = await self.quotation_attachment_ids(request_id)
            rows = [
                row
                for row in rows
                if not is_quotation_attachment(
                    kind=row.kind,
                    attachment_id=row.id,
                    quotation_attachment_ids=quotation_ids,
                )
            ]
        return rows

    async def open_attachment(
        self,
        *,
        attachment_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
    ) -> tuple[AttachmentView, bytes]:
        """取附件内容（下载用）。返回 `(元数据, 字节)`。

        ============================ 这里为什么是 403 而不是 404 ============================
        与"换 id 读别人的申请 → 404"看着矛盾，其实不是一回事：

            申请：id 是**猜得到的资源标识**，返回 404 是为了不泄露"它存在"
            附件：id 同样是 uuid，但**这一条附件确实存在于库里**，
                  调用方拿到的是"可见但无权"这一档

        所以判定分两层，与 `boundaries/deps.py` 的越权语义完全对齐：

            附件不存在（或已软删除）        → 404
            附件在，但它挂的申请看不到      → **403**
            申请也看得到                    → 200 内容

        元数据里的 `content_type` 用**入库时校验过的那一个**，
        不用请求里带的：那是服务端在"已经看过字节"之后写下来的事实。
        """
        if self._attachments is None or self._objects is None:
            raise BusinessError(
                "附件功能未启用（未装配对象存储）", status_code=503, code="ATTACHMENT_DISABLED"
            )
        attachment = await self._attachments.get(attachment_id)
        # 2A.14（2026-12-22）：管理员保留**已删附件的只读下载** ——
        # 列表里有只读入口（口径②），下载却没有的话"事后核对"仍差最后一步。
        # 普通用户不进这条分支：已删附件对他们依旧 404。
        if attachment is None and ROLE_ADMIN in set(roles):
            attachment = await self._attachments.get_including_deleted(attachment_id)
        if attachment is None:
            raise NotFoundError(f"附件不存在：{attachment_id}")

        scope = await self._scope_for(
            actor_id=actor_id, roles=roles, department_id=department_id
        )
        if (
            await self._requests.get_request(
                attachment.request_id, scope=scope, actor_id=actor_id
            )
            is None
        ):
            raise PermissionDeniedError("无权访问该附件")

        # 口径①（2026-12-22）：报价单是比价底牌，非商业角色不可下载 ——
        # 报 **404** 而不是 403：它根本不出现在这个角色的列表里，
        # "不存在"与"存在但你看不见"对这一档调用方是同一件事，
        # 这样也不会确认"这张申请挂过报价附件"这件事本身。
        if not sees_commercial_details(roles):
            quotation_ids = await self.quotation_attachment_ids(attachment.request_id)
            if is_quotation_attachment(
                kind=attachment.kind,
                attachment_id=attachment.id,
                quotation_attachment_ids=quotation_ids,
            ):
                raise NotFoundError(f"附件不存在：{attachment_id}")

        return attachment, self._objects.load(attachment.storage_key)

    async def remove_attachment(
        self,
        *,
        attachment_id: uuid.UUID,
        actor_id: uuid.UUID,
        roles: Sequence[str],
        department_id: uuid.UUID | None,
    ) -> AttachmentView:
        """删除附件。**软删除**（写 `deleted_at`），磁盘上的文件留着。

        ============================ 谁能删（口径②，2026-12-21 拍板） ============================
        **上传者本人**，且申请还没走到定标（AWARDED 起禁删，CLOSED 归档增删
        全禁）。旧口径"看得到就能删"会让申请人删掉采购上传的报价单 ——
        那是别人的工作产物；定标后再删则让"当时凭什么这么定"无从核对。
        管理员要回看已删附件走列表接口的只读入口（`list_attachments`）。

        越权语义照抄读取那条：
            附件不存在 / 已被删        → 404
            附件在，但它挂的申请看不到  → **403**
            看得到但不是上传者 / 已定标 → 403 / 409

        ============================ 为什么是软删除 ============================
        附件是审计证据（报价单、合同、发票）。物理删除会让"当时到底附了什么"
        永远查不出来 —— 计划里"常见坑"第 8 条写的就是这条。

        代价是**磁盘不会因为删除而变小**。这是刻意的取舍：留痕优先。
        真要回收空间，那是运维动作（"哪些文件在册"的判据见
        `scripts/testdata_cleanup.py` 的孤儿文件清理）。

        ============================ 为什么要写事件 ============================
        只标记删除、不写事件的话，时间线上看不出任何变化 ——
        事后查"这份合同怎么没了"就永远查不出来。
        事件里的 `filename` 是**删除那一刻**的快照。
        """
        if self._attachments is None:
            raise BusinessError(
                "附件功能未启用（未装配对象存储）", status_code=503, code="ATTACHMENT_DISABLED"
            )
        attachment = await self._attachments.get(attachment_id)
        if attachment is None:
            raise NotFoundError(f"附件不存在：{attachment_id}")

        scope = await self._scope_for(
            actor_id=actor_id, roles=roles, department_id=department_id
        )
        record = await self._requests.get_request(
            attachment.request_id, scope=scope, actor_id=actor_id
        )
        if record is None:
            raise PermissionDeniedError("无权删除该附件")

        # ============================ 谁能删（口径②，2026-12-21 拍板） ============================
        # 旧口径"看得到就能删"过于宽：申请人能看到自己单子的全部附件，
        # 却可以把采购上传的报价单删掉 —— 那是别人的工作产物。
        # 现在两层：**上传者本人**；且申请还没走到定标（AWARDED 起，
        # 附件是定价与验收依据，事后抽走让"当时凭什么这么定"无从核对）。
        if attachment.uploaded_by != actor_id:
            raise PermissionDeniedError("只有上传者本人可以删除这份附件")
        if record.status in _NO_DELETE_AFTER_STATUSES:
            raise BusinessError(
                f"这张申请已是 {record.status}，附件不可再删除"
                "（定标后附件是定价与验收的依据；归档后增删都不允许）",
                status_code=409,
                code="ATTACHMENT_LOCKED_AFTER_AWARD",
            )

        # 条件更新：`deleted_at IS NULL` 在 WHERE 里。返回 False = 别人已经删过了。
        # 这里报 **404 而不是 409**：对调用方来说"你要删的东西已经没了"与
        # "它从来不存在"是同一件事，而且这样重试是幂等的（第二次同样 404）。
        if not await self._attachments.soft_delete(attachment_id):
            raise NotFoundError(f"附件不存在：{attachment_id}")

        await self._events.append(
            request_id=attachment.request_id,
            event_type=ATTACHMENT_REMOVED,
            actor_id=actor_id,
            from_status=record.status,
            to_status=record.status,
            payload={
                "attachment_id": str(attachment.id),
                "filename": attachment.original_filename,
                "size_bytes": attachment.size_bytes,
                "kind": attachment.kind,
            },
        )
        await self._uow.commit()
        return attachment

