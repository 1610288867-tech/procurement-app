"""附件接口（M9）：上传、列表、下载。

============================ 三条纪律，缺一条就出事 ============================
1. **磁盘上的名字永远由服务端生成**（`infrastructure/object_store.py`），
   用户文件名只当元数据 —— 否则 `../../app/main.py` 就能覆盖源码。
2. **`uploads/` 绝不挂成静态目录**。附件只能经本文件的下载路由出来，
   那条路径上有鉴权；挂成静态目录等于"知道文件名就能下载"。
3. **下载一律 `Content-Disposition: attachment`**，并且 `Content-Type` 用
   **入库时校验过的那个**，不用请求里带的 —— 永远不要把用户上传的东西
   当页面渲染（那是把内容类型白名单之外的风险重新引回来）。

中文文件名的处理见 `_content_disposition`：RFC 5987 的 `filename*=UTF-8''…`，
直接塞进 header 会抛编码异常（计划里第 6 条坑）。

============================ 关于 `application/octet-stream` ============================
`curl -F`、脚本客户端、`python-multipart`（对没带类型的部分）都会送这个值。
那不是"另一种类型"，而是"**没告诉我**"，所以 `domain/attachments.py` 会用
**扩展名**补全类型 —— 但补完之后 magic bytes 与真解码一步都不会少。
边界层不需要为此写任何分支：规则全在领域层，这里只把错误转成统一错误体。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal, cast
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Response, UploadFile
from pydantic import BaseModel

from app.application.ports import AttachmentView
from app.boundaries.deps import CurrentUser, SessionDep

# 附件挂在申请上，所以装配直接复用采购申请的工厂 —— 可见范围、幂等、预算、
# 审批链全都在里面，另建一个只会多一份会漂移的装配代码。
# （依赖方向是单向的：本模块 import requests，requests 不知道附件的存在。）
from app.boundaries.http.requests import purchase_coordinator
from app.domain.attachments import MAX_ATTACHMENT_BYTES
from app.errors import BusinessError

router = APIRouter(tags=["附件"])

#: 与领域层的 `MAX_ATTACHMENT_BYTES` 一致，这里只是再声明一次给 OpenAPI 看。
#: 真正的判定在 `domain/attachments.py` —— 别在边界层重复实现一遍规则。
MAX_UPLOAD_BYTES = 10 * 1024 * 1024


class AttachmentOut(BaseModel):
    """附件的元数据。**不含 `storage_key`** —— 那是服务端的存储细节，
    暴露出去等于告诉调用方"磁盘上叫什么"，没有任何好处。"""

    id: uuid.UUID
    request_id: uuid.UUID
    kind: Literal["QUOTATION", "CONTRACT", "INVOICE", "RECEIPT", "OTHER"]
    original_filename: str
    content_type: str
    size_bytes: int
    sha256: str
    uploaded_by: uuid.UUID
    created_at: datetime
    #: 管理员列表（含已删的只读入口）才非空；普通用户的列表只含有效附件。
    deleted_at: datetime | None = None

    @classmethod
    def of(cls, view: AttachmentView) -> AttachmentOut:
        return cls(
            id=view.id,
            request_id=view.request_id,
            kind=cast(Literal["QUOTATION", "CONTRACT", "INVOICE", "RECEIPT", "OTHER"], view.kind),  # 入库时已按词表校验
            original_filename=view.original_filename,
            content_type=view.content_type,
            size_bytes=view.size_bytes,
            sha256=view.sha256,
            uploaded_by=view.uploaded_by,
            created_at=view.created_at,
            deleted_at=getattr(view, "deleted_at", None),
        )


def _content_disposition(filename: str) -> str:
    """把文件名安全地塞进 `Content-Disposition`。

    非 ASCII 文件名（中文是最常见的情况）**不能**直接写进 header：
    HTTP 头是 latin-1，Starlette 会在编码时抛 `UnicodeEncodeError`，接口直接 500。
    正确写法是 RFC 5987 的 `filename*=UTF-8''<百分号编码>`；
    同时给一个 ASCII 版 `filename=` 兜住不认识 `filename*` 的老客户端。
    ASCII 兜底还要剥掉引号与换行：`\r\n` 是合法 ASCII，原样写进
    `filename="…"` 就是响应头注入。
    """
    ascii_fallback = (
        filename.encode("ascii", "replace")
        .decode("ascii")
        .replace('"', "_")
        .replace("\r", "_")
        .replace("\n", "_")
    )
    return f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{quote(filename)}"


@router.post(
    "/api/v1/requests/{request_id}/attachments",
    response_model=AttachmentOut,
    status_code=201,
    summary="上传附件（PDF / JPEG / PNG，≤ 10 MB）",
)
async def upload_attachment(
    request_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
    file: Annotated[UploadFile, File(description="要上传的文件")],
    kind: Annotated[str | None, Form(description="用途：QUOTATION/CONTRACT/INVOICE/RECEIPT/OTHER")] = None,
) -> AttachmentOut:
    """上传。

    大小先用 `file.size`（multipart 头里声明的字节数）前置判断，超限直接 422：
    先 `await file.read()` 全量进内存再判，等于"超限文件也要先吃满内存"。
    字节级校验仍在领域层（这里只是省内存的前置闸）；`size` 缺失（罕见客户端）
    就退回读后再验的老路径。
    """
    if file.size is not None and file.size > MAX_ATTACHMENT_BYTES:
        limit_mb = MAX_ATTACHMENT_BYTES // (1024 * 1024)
        raise BusinessError(
            f"文件超过 {limit_mb} MB 上限（当前 {file.size / 1024 / 1024:.1f} MB）",
            code="FILE_TOO_LARGE",
        )
    content = await file.read()
    view = await purchase_coordinator(session).upload_attachment(
        request_id=request_id,
        actor_id=user.id,
        roles=user.roles,
        department_id=user.department_id,
        filename=file.filename,
        declared_type=file.content_type,
        content=content,
        kind=kind,
    )
    return AttachmentOut.of(view)


@router.get(
    "/api/v1/requests/{request_id}/attachments",
    response_model=list[AttachmentOut],
    summary="某张申请的附件列表（新的在前）",
)
async def list_attachments(
    request_id: uuid.UUID, user: CurrentUser, session: SessionDep
) -> list[AttachmentOut]:
    rows = await purchase_coordinator(session).list_attachments(
        request_id=request_id,
        actor_id=user.id,
        roles=user.roles,
        department_id=user.department_id,
    )
    return [AttachmentOut.of(row) for row in rows]


@router.delete(
    "/api/v1/attachments/{attachment_id}",
    status_code=204,
    summary="删除附件（**软删除**：留审计痕迹，磁盘文件不删）",
    responses={
        403: {"description": "附件存在，但它挂的申请不在你的可见范围内"},
        404: {"description": "不存在，或已被删除（删除是幂等的）"},
    },
)
async def delete_attachment(
    attachment_id: uuid.UUID, user: CurrentUser, session: SessionDep
) -> Response:
    """删除附件。

    **204 而不是 200**：元数据已经没意义了，没有响应体可给。

    **软删除**：库里标记 `deleted_at`，磁盘文件留着 —— 附件是审计证据。
    与"看不到就删不了"配套的是：时间线上会留下一条 `ATTACHMENT_REMOVED`，
    所以"传过又删了"这件事本身仍然可查。
    """
    await purchase_coordinator(session).remove_attachment(
        attachment_id=attachment_id,
        actor_id=user.id,
        roles=user.roles,
        department_id=user.department_id,
    )
    return Response(status_code=204)


@router.get(
    "/api/v1/attachments/{attachment_id}/download",
    summary="下载附件（鉴权；一律作为附件下载，不内联渲染）",
    response_class=Response,
    responses={
        403: {"description": "附件存在，但它挂的申请不在你的可见范围内"},
        404: {"description": "不存在，或已被删除"},
    },
)
async def download_attachment(
    attachment_id: uuid.UUID, user: CurrentUser, session: SessionDep
) -> Response:
    view, content = await purchase_coordinator(session).open_attachment(
        attachment_id=attachment_id,
        actor_id=user.id,
        roles=user.roles,
        department_id=user.department_id,
    )
    if len(content) == 0:
        # 库里记着、磁盘上没有：这是**必须让人看见**的不一致，不能静默返回空文件
        raise BusinessError(
            "附件内容缺失（存储与记录不一致），请联系管理员核对",
            status_code=500,
            code="ATTACHMENT_CONTENT_MISSING",
        )
    headers = {
        "Content-Disposition": _content_disposition(view.original_filename),
        # 内容不可变（同一 id 永远同一份字节），让浏览器放心缓存；
        # 但**不要** public：这是有权限的内容，中介缓存不该存。
        "Cache-Control": "private, max-age=3600",
        "X-Content-Type-Options": "nosniff",
    }
    # 2A.14（2026-12-22）：管理员下载**已删**附件时带上删除标记 ——
    # 响应本身与在册附件无差别会让"这份是已删历史"无人知晓。
    deleted_at = getattr(view, "deleted_at", None)
    if deleted_at is not None:
        headers["X-Attachment-Deleted-At"] = deleted_at.isoformat()
    return Response(
        content=content,
        media_type=view.content_type,
        headers=headers,
    )
