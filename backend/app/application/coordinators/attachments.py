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
    safe_kind,
    validate_upload,
)
from app.domain.events import ATTACHMENT_ADDED, ATTACHMENT_REMOVED
from app.errors import (
    BusinessError,
    NotFoundError,
    PermissionDeniedError,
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
        return await self._attachments.list_for_request(request_id)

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

        ============================ 谁能删 ============================
        与读取**同一条判定**：能看到这张申请，就能删它挂的附件。
        上传用的也是这条（见 `upload_attachment`）—— 三处口径一致，
        不会出现"能传不能删"或"看不到却能删"这种自相矛盾的组合。

        越权语义照抄读取那条：
            附件不存在 / 已被删        → 404
            附件在，但它挂的申请看不到  → **403**
            看得到                     → 删除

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

