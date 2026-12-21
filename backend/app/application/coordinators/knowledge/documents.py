"""文档上传、索引、重试、归档、恢复与列表（原 knowledge.py 逐字迁入）。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.exc import IntegrityError

from app.application.coordinators.knowledge._core import KnowledgeOpsCore
from app.application.coordinators.knowledge._shared import (
    ALLOWED_CONTENT_TYPES,
    MAX_DOC_CHARS,
    _doc_snapshot,
    _infer_content_type,
    _reference_facts,
    logger,
)
from app.domain.chunking import chunk_text, normalize_text
from app.errors import BusinessError, ConflictError, NotFoundError
from app.infrastructure.records.knowledge import DOC_FAILED, DOC_PENDING


class DocumentsOpsMixin(KnowledgeOpsCore):
    # ------------------------------------------------------------------ 文档入库

    async def upload_doc(
        self,
        *,
        actor_id: uuid.UUID,
        source_key: str,
        title: str,
        version: int | None,
        effective_from: datetime | None,
        filename: str | None,
        content_type: str,
        raw: bytes,
    ) -> dict[str, Any]:
        """上传一份制度文档：落原文 → 切分 → 算向量 → 存片段。

        `version` 不传就**自动取下一版**（`MAX + 1`）—— 这是最常见的用法：
        "这是这份制度的新版本"。传了就按传的算（允许补录历史版本）。

        ============================ 失败也要留下文档 ============================
        切分 / 向量化失败时，文档**留在 `FAILED` 并带上原因**，而不是根本不建。
        否则用户看到的是"上传失败了"，但不知道是文件的问题还是系统的问题；
        留下一条 `FAILED` 记录，管理页就能显示"为什么这一版没生效"。
        """
        source_key = source_key.strip()
        title = title.strip()
        if not source_key or not title:
            raise BusinessError(
                "source_key 与标题都不能为空（source_key 是「同一份制度」的稳定标识）",
                status_code=422,
                code="KNOWLEDGE_DOC_FIELDS_REQUIRED",
            )
        # 类型：**先看声明，只在声明缺失时**按扩展名补全一次。
        #
        # ⚠️ 顺序不能反。反过来（扩展名优先）会让"声明 application/pdf、文件名 .txt"
        # 这种组合被当成纯文本收下 —— 实测踩到：一条"应当被拒"的用例变成了 201。
        # 声明是本意，扩展名只是它在 multipart 里丢了之后的**兜底**。
        resolved_type: str | None = content_type
        if resolved_type in (None, "", "application/octet-stream"):
            resolved_type = _infer_content_type(filename)
        if resolved_type not in ALLOWED_CONTENT_TYPES:
            raise BusinessError(
                f"制度文档目前只收纯文本与 Markdown（收到 {resolved_type or '未知类型'}）",
                status_code=422,
                code="KNOWLEDGE_DOC_TYPE_UNSUPPORTED",
            )
        # 补全之后的类型要带下去：后面按它选落盘后缀
        content_type = resolved_type

        text = normalize_text(self._decode(raw))
        if not text:
            raise BusinessError(
                "文件里没有可用的文本内容", status_code=422, code="KNOWLEDGE_DOC_EMPTY"
            )
        if len(text) > MAX_DOC_CHARS:
            raise BusinessError(
                f"文本长度 {len(text)} 超过上限 {MAX_DOC_CHARS} 字符"
                "（这一版会全量切分并逐片算向量，太大请拆分后分次上传）",
                status_code=422,
                code="KNOWLEDGE_DOC_TOO_LARGE",
            )

        if version is None:
            version = await self._knowledge.latest_version_of(source_key) + 1
        elif version <= 0:
            raise BusinessError("版本号必须为正整数", status_code=422, code="KNOWLEDGE_VERSION_INVALID")
        # **显式查重**，把"这一版传过了"变成一句人话的 409。
        # 不查的话，唯一的拦截点是切分/向量化之后的 flush —— 那时异常从
        # "插入片段"那条 SQL 冒出来，`except IntegrityError` 接不住，
        # 用户看到的是 503「数据库暂不可用」（实测踩到，指错方向）。
        # 并发下仍然由 `uq_knowledge_doc_version` 兜底（见下面那个 except）。
        if await self._knowledge.version_exists(source_key=source_key, version=version):
            raise ConflictError(
                f"《{title}》的第 {version} 版已经存在了（同一份制度同一版本只能传一次）"
            )

        # 原文落盘（**UUID 命名**，沿用 M9 纪律：永不用用户提供的文件名）
        suffix = ALLOWED_CONTENT_TYPES[content_type]
        storage_key = self._store.save(raw, suffix)

        try:
            doc = await self._knowledge.create_doc(
                source_key=source_key,
                title=title,
                version=version,
                effective_from=effective_from or datetime.now(UTC),
                storage_key=storage_key,
                filename=filename,
                content_type=content_type,
                content=text,
                embedding_model=self._embedder.name,
                uploaded_by=actor_id,
            )
            # H-002：审计与「建行 + PENDING 提交」**同一事务**（受理成功就留痕）。
            # 处理失败（502）时这条审计仍然成立 —— 它记的是“受理”，不是“处理结果”；
            # `after.status` 也如实是受理时的 PENDING，不是最终 READY/FAILED。
            if self._audit is not None:
                await self._audit.record(
                    action="KNOWLEDGE_DOC_UPLOAD",
                    target_type="knowledge_doc",
                    target_id=str(doc.id),
                    before=None,
                    after=_doc_snapshot(doc),
                )
            # **先把 PENDING 提交，再去切分/算向量。** 原先两件事在同一个事务里，
            # 失败时连同文档行一起回滚 —— 管理页看到的是"上传失败"，但库里
            # 一条记录都没有，于是「显示失败原因」和「重试」都无从下手（实测：
            # 模型没起时上传得到 500 INTERNAL_ERROR，列表里什么都没有）。
            await self._uow.commit()
        except IntegrityError as exc:
            # `UNIQUE(source_key, version)`：这一版已经传过了。
            # 落盘的原文要删掉 —— 否则文件永远留在磁盘上没人引用
            # （对象存储没有"垃圾回收"，只有人工清理脚本会看它）。
            await self._uow.rollback()
            self._store.delete(storage_key)
            raise ConflictError(
                f"《{title}》的第 {version} 版已经存在了（同一份制度同一版本只能传一次）"
            ) from exc
        except Exception:
            # 行没建成功（连接断开 / 审计失败 / 其它异常）：回滚后库里没有这条文档，
            # 落盘的原文同样成了没人引用的孤儿 —— 与撞号分支同一处理，原样上抛
            # （错误码不变，由调用方决定给客户端看什么）。
            await self._uow.rollback()
            self._store.delete(storage_key)
            raise

        try:
            await self._index(doc.id, text)
            await self._uow.commit()
        except Exception as exc:
            await self._uow.rollback()
            # 失败原因必须留下：它是用户唯一能自救的线索，也是重试入口的对象。
            await self._fail_doc(doc.id, exc)
            if isinstance(exc, BusinessError):
                raise
            raise BusinessError(
                f"制度文档处理失败：{type(exc).__name__}: {exc}",
                status_code=502,
                code="KNOWLEDGE_DOC_PROCESSING_FAILED",
            ) from exc

        # 与 `list_docs` **同一个形状**（直接复用它，不手拼第二份）：
        # 上传的响应体与列表里那一行长得一样，前端才能只写一套渲染。
        # 手拼一份的代价是实测过的 —— 少三个字段（`filename` / `failure_reason` /
        # `created_at`）而 Pydantic 对**可选**字段缺失照样报错，成了"上传成功但响应 500"。
        return await self._doc_payload(doc)

    async def retry_doc(self, *, doc_id: uuid.UUID) -> dict[str, Any]:
        """重新切分 + 向量化一份**失败**的文档（不重新上传）。

        原文已经在 `knowledge_docs.content` 里（上传时归一化过），所以重试不需要
        用户再选一次文件。这是 `FAILED` 记录留下的全部意义：处理失败 ≠ 上传失败。

        两道并发守卫：先判 `FAILED`（给一句人话），再用 `claim_failed_doc` 的
        条件更新**原子认领**（真正的守卫）。两个管理员同时点，只有一个真正跑。
        """
        doc = await self._knowledge.get_doc(doc_id)
        if doc is None:
            raise NotFoundError(f"制度文档不存在：{doc_id}")
        if not doc.active:
            raise ConflictError("这份文档已停用；先恢复，再重新处理")
        if doc.status != DOC_FAILED:
            raise ConflictError(f"只有失败的文档可以重新处理；这份当前是 {doc.status}")
        # 快照要在**认领之前**取：认领会把 `failure_reason` 清空
        # （`claim_failed_doc` 的 values 里写着），之后就查不到“为什么失败”了。
        before = _doc_snapshot(doc)
        if not await self._knowledge.claim_failed_doc(doc_id):
            raise ConflictError("这份文档刚刚被其他人重新处理了，请刷新后再看")
        # H-002：审计与「认领（FAILED → PENDING）」同事务；没认领成功就没有这条审计。
        # 之后处理再失败也不补记 —— 口径是“受理成功才审计”，处理结果看文档自身状态。
        if self._audit is not None:
            await self._audit.record(
                action="KNOWLEDGE_DOC_RETRY",
                target_type="knowledge_doc",
                target_id=str(doc_id),
                before=before,
                after={**before, "status": DOC_PENDING, "failure_reason": None},
            )
        await self._uow.commit()

        text = doc.content
        try:
            await self._index(doc_id, text)
            await self._uow.commit()
        except Exception as exc:
            await self._uow.rollback()
            await self._fail_doc(doc_id, exc)
            if isinstance(exc, BusinessError):
                raise
            raise BusinessError(
                f"制度文档处理仍然失败：{type(exc).__name__}: {exc}",
                status_code=502,
                code="KNOWLEDGE_DOC_PROCESSING_FAILED",
            ) from exc

        fresh = await self._knowledge.get_doc(doc_id)
        if fresh is None:  # pragma: no cover - 刚提交过的行不会在两步之间消失
            raise NotFoundError(f"制度文档不存在：{doc_id}")
        return await self._doc_payload(fresh)

    async def archive_doc(
        self, *, doc_id: uuid.UUID, reason: str
    ) -> dict[str, Any]:
        """停用/归档一份文档：**不删原文与片段，只退出检索**。

        与供应商停用同一个模式：条件更新 `active=True -> False`，两个管理员
        同时点时只有一个成功；原因存进文档，也写进审计。
        """
        reason = reason.strip()
        if not reason:
            raise BusinessError("停用原因不能为空", status_code=422, code="KNOWLEDGE_ARCHIVE_REASON_REQUIRED")
        doc = await self._knowledge.get_doc(doc_id)
        if doc is None:
            raise NotFoundError(f"制度文档不存在：{doc_id}")
        if not doc.active:
            raise ConflictError("这份文档已经停用了")
        before = _doc_snapshot(doc)
        if not await self._knowledge.archive_doc(doc_id, reason=reason):
            raise ConflictError("这份文档刚刚被其他人停用了，请刷新后再看")
        if self._audit is not None:
            await self._audit.record(
                action="KNOWLEDGE_DOC_ARCHIVE",
                target_type="knowledge_doc",
                target_id=str(doc_id),
                before=before,
                after={**before, "active": False, "archive_reason": reason},
            )
        await self._uow.commit()
        fresh = await self._knowledge.get_doc(doc_id, populate_existing=True)
        if fresh is None:  # pragma: no cover
            raise NotFoundError(f"制度文档不存在：{doc_id}")
        return await self._doc_payload(fresh)

    async def restore_doc(self, *, doc_id: uuid.UUID) -> dict[str, Any]:
        """恢复一份已停用文档：重新参与检索（不重算向量）。"""
        doc = await self._knowledge.get_doc(doc_id)
        if doc is None:
            raise NotFoundError(f"制度文档不存在：{doc_id}")
        if doc.active:
            raise ConflictError("这份文档没有停用，不需要恢复")
        before = _doc_snapshot(doc)
        if not await self._knowledge.restore_doc(doc_id):
            raise ConflictError("这份文档刚刚被其他人恢复了，请刷新后再看")
        if self._audit is not None:
            await self._audit.record(
                action="KNOWLEDGE_DOC_RESTORE",
                target_type="knowledge_doc",
                target_id=str(doc_id),
                before=before,
                after={**before, "active": True, "archive_reason": None},
            )
        await self._uow.commit()
        fresh = await self._knowledge.get_doc(doc_id, populate_existing=True)
        if fresh is None:  # pragma: no cover
            raise NotFoundError(f"制度文档不存在：{doc_id}")
        return await self._doc_payload(fresh)

    async def _fail_doc(self, doc_id: uuid.UUID, exc: BaseException) -> None:
        """把失败原因写回文档。**独立提交**：主事务已经回滚，这条记录不能再被回滚掉。

        写失败本身只记 warning —— 保洁失败不该把用户看到的原始错误换掉
        （与 `audit_sink` 同一个取舍）。
        """
        reason = f"{type(exc).__name__}: {exc}"
        try:
            await self._knowledge.mark_failed(doc_id, reason=reason)
            await self._uow.commit()
        except Exception as mark_exc:  # pragma: no cover - 需要数据库同时不可用
            await self._uow.rollback()
            logger.warning(
                "knowledge doc failure not recorded doc_id=%s error=%r", doc_id, mark_exc
            )

    async def _doc_payload(self, doc: Any) -> dict[str, Any]:
        """一条文档的对外形状（上传与列表共用）。"""
        return {
            "id": str(doc.id),
            "source_key": doc.source_key,
            "title": doc.title,
            "version": doc.version,
            "effective_from": doc.effective_from.isoformat(),
            "filename": doc.filename,
            "status": doc.status,
            "active": bool(doc.active),
            "archive_reason": doc.archive_reason,
            "archived_at": doc.archived_at.isoformat() if doc.archived_at else None,
            "embedding_model": doc.embedding_model,
            "chunk_count": await self._knowledge.chunk_count_of(doc.id),
            "content_chars": len(doc.content),
            "failure_reason": doc.failure_reason,
            "created_at": doc.created_at.isoformat(),
        }

    async def _index(self, doc_id: uuid.UUID, text: str) -> int:
        """切分 + 算向量 + 入库。返回片段数。

        向量在**这里**算（而不是数据库里）：数据库只负责"存向量、按距离排序"，
        "怎么把文本变成向量"是模型的事 —— 把它塞进 SQL 会绑定死某一种实现。
        """
        chunks = chunk_text(text)
        if not chunks:
            await self._knowledge.mark_failed(doc_id, reason="切分后没有任何片段")
            raise BusinessError(
                "切分后没有任何片段（文本可能全是空白）",
                status_code=422,
                code="KNOWLEDGE_CHUNK_EMPTY",
            )
        # 向量**批量算**：一份制度几十个片段，逐条发 HTTP 会把"上传一份制度"
        # 变成几十次往返（真模型时这一步是主要耗时）。
        vectors = await self._embedder.embed([chunk.content for chunk in chunks])
        prepared = [
            (
                chunk.chunk_no,
                chunk.content,
                chunk.start_offset,
                chunk.end_offset,
                vector,
            )
            for chunk, vector in zip(chunks, vectors, strict=True)
        ]
        count = await self._knowledge.replace_chunks(doc_id, prepared)
        await self._knowledge.mark_ready(doc_id)
        return count

    @staticmethod
    def _decode(raw: bytes) -> str:
        """字节 → 文本。**解码失败要报出来**，不能悄悄用替换字符。

        `errors="replace"` 会把乱码变成 `\\ufffd`，于是"文件编码不对"这件事
        就变成了"文本里有一堆问号" —— 切分照样成功、检索照样能跑，
        只是检索出来的是垃圾。GBK 文件（国内制度文档很常见）就会踩这一条。
        """
        for encoding in ("utf-8", "utf-8-sig", "gb18030"):
            try:
                return raw.decode(encoding)
            except UnicodeDecodeError:
                continue
        raise BusinessError(
            "文件编码无法识别（试过 UTF-8 / GB18030）—— 请另存为 UTF-8 后重传",
            status_code=422,
            code="KNOWLEDGE_DOC_ENCODING",
        )

    # ------------------------------------------------------------------ 管理页读接口

    async def list_docs(self) -> list[dict[str, Any]]:
        docs = await self._knowledge.list_docs()
        return [await self._doc_payload(doc) for doc in docs]

    async def list_chunks(self, *, doc_id: uuid.UUID) -> list[dict[str, Any]]:
        """这份文档的切分结果（**排障入口**：一眼看出是没检索到还是切碎了）。"""
        doc = await self._knowledge.get_doc(doc_id)
        if doc is None:
            raise NotFoundError(f"制度文档不存在：{doc_id}")
        chunks = await self._knowledge.list_chunks(doc_id)
        return [
            {
                "chunk_no": chunk.chunk_no,
                "content": chunk.content,
                "start_offset": chunk.start_offset,
                "end_offset": chunk.end_offset,
                "length": chunk.end_offset - chunk.start_offset,
            }
            for chunk in chunks
        ]

    async def doc_references(
        self, *, doc_id: uuid.UUID, limit: int = 10
    ) -> dict[str, Any]:
        """某份精确文档版本被哪些历史回答引用，供归档前判断影响范围。

        只读且只白名单返回问题与引用片段定位；不返回会话 id、用户 id 或完整回答。
        其它版本同 `source_key` 的引用不混算。
        """
        doc = await self._knowledge.get_doc(doc_id)
        if doc is None:
            raise NotFoundError(f"制度文档不存在：{doc_id}")
        total = await self._knowledge.count_message_references(doc_id)
        rows = await self._knowledge.recent_message_references(doc_id, limit=limit)
        recent = []
        for message, question in rows:
            versions, chunk_ids = _reference_facts(message.sources, doc_id)
            recent.append(
                {
                    "question": question or "（历史问题不可用）",
                    "answered_at": message.created_at.isoformat(),
                    "doc_versions": versions,
                    "chunk_ids": chunk_ids,
                }
            )
        return {
            "doc_id": str(doc.id),
            "source_key": doc.source_key,
            "title": doc.title,
            "version": int(doc.version),
            "reference_count": total,
            "recent_references": recent,
        }

