"""Agent 运行记录、查询改写、查制度工具与轨迹收集（原 knowledge.py 逐字迁入）。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from app.application.agent import AgentStep, run_agent
from app.application.coordinators.knowledge._core import KnowledgeOpsCore
from app.application.coordinators.knowledge._shared import (
    _seeded_sources,
    logger,
)
from app.application.ports import (
    ModelUsage,
)
from app.application.tools import agent_used_tools
from app.domain.agent_answer import direct_guard_answer
from app.domain.agent_run import RESUMABLE_STATUSES, RUN_FINISHED
from app.domain.grounded_answer import (
    Source,
)
from app.domain.prompts import select_prompt
from app.domain.query_rewrite import (
    ConversationContext,
)
from app.errors import ConflictError, NotFoundError


class AgentOpsMixin(KnowledgeOpsCore):
    @asynccontextmanager
    async def _agent_run(
        self,
        *,
        session_id: uuid.UUID,
        actor_id: uuid.UUID,
        question: str,
        run_id: uuid.UUID | None,
        prompt_version: str,
    ) -> AsyncIterator[tuple[uuid.UUID, list[dict[str, Any]], Any, int]]:
        """一次 Agent 运行的**生命周期**：开 → （跑）→ 结束或标中断。

        产出 `(run_id, 已记录的轨迹, checkpoint 回调)`。

        ============================ 为什么用**请求那个会话**，而不是自己开一个 ============================
        第一版用的是独立会话（`SessionFactory()`），理由听起来很正当：
        "断点要真落盘，就得 commit，而请求会话里可能压着别的东西"。

        实测撞到了它的**致命前提**：独立会话**看不到请求会话里尚未提交的行**。
        `agent_runs.session_id` 外键指向 `chat_sessions`，而那个会话行是
        `_prepare` 在**请求会话里刚建、还没提交**的 →
        独立会话插入时外键直接违约（`ForeignKeyViolation`）。
        在集成测试的夹具（外层事务 + savepoint）里 100% 复现。

        更根本的是：**一次请求里的东西本来就该在同一个事务边界内**。
        "断点"要的是"每一步之后让状态对后来者可见"，而那不需要另一个会话 ——
        只需要**提交**。用请求会话提交，语义反而更正确：
        已经跑过的步骤与它引用的会话、消息一起可见，不会出现
        "运行记录说存在、它引用的会话却还没提交"这种半截状态。

        代价要说清：这里的 `commit()` 会把请求会话里**已积压的东西一起提交**
        （例如 `_prepare` 追加的那条用户消息）。这可以接受，因为那些都是
        **只追加**的写入（消息、运行记录），没有"回滚它们才有意义"的语义。

        ============================ 三种退出，三种状态 ============================
            正常跑完                    → `FINISHED`
            调用方自己出错               → `FAILED`
            生成器被提前关闭（SSE 断开） → `INTERRUPTED`（**可续跑**）

        ⚠️ **"进程被杀"这一支这里接不住**（没有任何代码会执行）。
        它的兜底是**下一次请求**触发的 `sweep_stale_running`：
        把卡住的 `RUNNING` 按时间判成 `INTERRUPTED`。两者合起来才闭环。
        """
        # 顺手把卡住的 RUNNING 判成 INTERRUPTED —— 被杀的进程不会自己写库，
        # 只能由后来者按时间判定。必须**发生在开始新的运行之前**。
        swept = await self._run_repo.sweep_stale_running()
        if swept:
            await self._uow.commit()
            logger.info("把 %d 次卡住的 Agent 运行标成中断", swept)

        # ============================ `run_id` 是"续跑键"，不是"指定新建 id"的键 ============================
        # 第一版把 `run_id` 直接拿去 `start()`（= INSERT 一个指定 id 的行）——
        # 而续跑时那一行**本来就在库里**，于是主键冲突 →
        # 被全局异常处理器翻成 503「数据库暂不可用」（实测撞到，指错方向）。
        #
        # 正确语义：传了 `run_id` 就是**接着那一次跑**，所以先加载它、校验它。
        # 也让"传一个不存在的 id"变成明确的 404 而不是 500。
        if run_id is not None:
            existing = await self._run_repo.get(run_id)
            if existing is None:
                raise NotFoundError(f"这次 Agent 运行不存在：{run_id}")
            if existing.actor_id != actor_id:
                # 别人的运行不能被你接着跑（与"别人的会话一律 404"同一个口径：
                # 不告诉它存在）。**这一条是权限边界**，不是体验优化。
                raise NotFoundError(f"这次 Agent 运行不存在：{run_id}")
            if existing.status not in RESUMABLE_STATUSES:
                raise ConflictError(
                    f"这次运行的状态是 {existing.status}，不能续跑"
                    "（只有中断的运行可以续跑）"
                )
            run = existing
            recorded: list[dict[str, Any]] = list(run.trace or [])
            # 让"正在续跑"这件事立刻可见：别的请求不会再把它当成可续跑的。
            run_version = await self._run_repo.mark_running(run_id=run.id)
            if run_version is None:
                raise ConflictError("这次运行已被其他请求接续")
            await self._uow.commit()
        else:
            run = await self._run_repo.start(
                session_id=session_id,
                actor_id=actor_id,
                question=question,
                prompt_version=prompt_version,
            )
            # **一开始就提交**：后面若在第一步之前就被杀掉，这次运行至少是可见的
            # （否则它连"存在过"都没留下，续跑无从谈起）。
            await self._uow.commit()
            recorded = []
            run_version = int(run.version)

        async def checkpoint(trace: list[dict[str, Any]]) -> None:
            """每步之后落盘。**这就是"断点"的全部实现。**"""
            saved = await self._run_repo.save_trace(
                run_id=run.id,
                trace=trace,
                expected_version=run_version,
            )
            if not saved:
                raise ConflictError("这次运行已被新的 Worker 接续，旧轨迹不再写入")
            await self._uow.commit()

        try:
            yield run.id, recorded, checkpoint, run_version
        except GeneratorExit:
            # 客户端断开（SSE 生成器被关闭）：这是**可续跑**的中断。
            # 断开**当场**标 INTERRUPTED（2026-12-22，审查"Agent 断开即标中断"）：
            # 旧做法留给 sweep_stale_running 惰性判定，前端"接续跑"要等到
            # 下一次请求触发 sweep 才认它是可续的 —— 断开与可续之间隔了一拍。
            # 这里**可以 await**（生成器关闭只禁 yield，不禁 await）；
            # 万一标失败（连接复位把任务一起取消），兜底仍是 sweep ——
            # 少一次精确标记，换来不会在关闭过程中抛二次异常。
            try:
                interrupted = await self._run_repo.mark_interrupted(
                    run_id=run.id,
                    reason="客户端断开，运行标为中断（可接续跑）",
                    expected_version=run_version,
                )
                if interrupted:
                    await self._uow.commit()
                    logger.info("Agent 运行 %s 因客户端断开标为中断", run.id)
            except Exception:  # noqa: BLE001 - 关闭路径上不能再抛
                logger.warning(
                    "Agent 运行 %s 断开时标中断失败，留给 sweep 判定",
                    run.id,
                    exc_info=True,
                )
            raise
        except Exception as exc:  # noqa: BLE001 - 要如实归类后重新抛出
            await self._run_repo.mark_failed(
                run_id=run.id,
                reason=type(exc).__name__,
                expected_version=run_version,
            )
            await self._uow.commit()
            raise

    async def _finish_run(
        self,
        *,
        run_id: uuid.UUID,
        answer: str,
        stop_reason: str,
        expected_version: int,
    ) -> None:
        """把这次运行标成 `FINISHED` 并留下最终回答。

        **不传轨迹**：完整轨迹由 `checkpoint`（每步一次 `save_trace`）负责，
        这里只改状态与回答。第一版在这里用**给界面看的精简 steps** 覆盖了轨迹，
        把 `call_id` / `arguments` 抹掉了 —— 于是续跑失效（实测撞到）。

        **用请求那个会话**：与 `_agent_run` 同一个理由（见那里的说明）。
        """
        finished = await self._run_repo.finish(
            run_id=run_id,
            status=RUN_FINISHED,
            answer=answer,
            stop_reason=stop_reason,
            expected_version=expected_version,
        )
        if not finished:
            raise ConflictError("这次运行已被新的 Worker 接续，旧结果不再写入")
        await self._uow.commit()

    async def _rewrite_context(
        self, *, session_id: uuid.UUID
    ) -> ConversationContext | None:
        """取“改写检索 query”所需的最小上下文：上一轮问题 + 上一轮来源标题。

        只取**一条**上一轮：追问通常紧挨着上一轮；再往前的上下文对规则改写没有帮助，
        反而会把更早的话题混进来。来源标题来自 `chat_messages.sources` 的不可变快照 ——
        它记录的是**回答当时**引用了哪份制度，不受后来文档改动影响。
        """
        rows = await self._knowledge.recent_messages(session_id, limit=2)
        if not rows:
            return None
        previous_question = ""
        for record in reversed(rows):
            if record.role == "USER":
                previous_question = (record.content or "").strip()
                break
        titles: list[str] = []
        for record in reversed(rows):
            if record.role != "ASSISTANT" or not record.sources:
                continue
            for source in record.sources:
                title = (source or {}).get("doc_title")
                if isinstance(title, str) and title.strip() and title not in titles:
                    titles.append(title.strip())
            if titles:
                break
        if not previous_question or not titles:
            return None
        return ConversationContext(
            previous_question=previous_question,
            doc_titles=tuple(titles[:3]),
        )
    # ---------------------------------------------------------- 查制度工具（search_policy）

    def policy_tool(self) -> Any:
        """给 MCP server / 脚本用的只读检索器（阶段 4.5）。

        与 Agent 里那个 `search_policy` **是同一个实现**：只是没有"正文里已经检索到的
        片段"可接，所以编号从 1 开始。`prepared` 传空字典而不是 `None`，
        是为了让 `_policy_searcher` 的 `known` 与 `base` 逻辑原样成立。
        """
        return self._policy_searcher({"sources": []}, extra=[])

    def _policy_searcher(
        self, prepared: dict[str, Any], *, extra: list[dict[str, Any]]
    ) -> Any:
        """造一个"查制度原文"的检索器 —— 它就是 Agent 的 `search_policy` 工具实现。

        ============================ 为什么它必须住在协调者里 ============================
        检索口径要与"制度问答"那条路**完全一致**：同一个 embedder、同一个模型过滤、
        同一个 `source_key_prefix`。任何一处抄两遍，就会出现
        "同一句话在工具里查到的片段和正文里查到的不一样" —— 而这种不一致
        不会报错，只会让回答和来源对不上。

        ============================ 编号是**全局**的，而且续跑后不变 ============================
        新片段编号 = `len(prepared["sources"]) + len(extra) + 1`。
        `extra` 在首次跑时为空；续跑时由已记录的轨迹**预填**（见 `_seeded_sources`），
        于是这次新查到的片段不会复用上次的编号 —— 否则模型引用的 `[6]`
        会突然指到另一片原文，而**校验照样通过**（编号真实存在），
        这是最难发现的一类错。
        """
        #: `chunk_id → 给模型的片段载荷`。已检索到的片段与续跑记录里的都算"已知"：
        #: 同一片原文只该有一个编号（两个编号会让用户看到两张一样的引用卡片）。
        known: dict[str, dict[str, Any]] = {
            source.chunk_id: self._source_payload(source)
            for source in prepared["sources"]
        }
        for row in extra:
            chunk_id = str(row.get("chunk_id") or "")
            if chunk_id:
                known.setdefault(chunk_id, row)
        base = len(prepared["sources"])

        async def _search(query: str, limit: int) -> Any:
            # 局部 import：`tools` 会 import 采购/审批协调者，模块级导入会成环
            from app.application.tools import MAX_POLICY_PASSAGES, ToolOutcome

            text = (query or "").strip()
            if len(text) < 2:
                return ToolOutcome(
                    ok=False,
                    payload={"error": "检索词太短，请给出具体的关键词（如『紧急采购 事后说明』）"},
                    summary="查制度：检索词过短",
                )
            wanted = max(1, min(int(limit or MAX_POLICY_PASSAGES), MAX_POLICY_PASSAGES))
            embedding = (await self._embedder.embed([text]))[0]
            if not any(embedding):
                return ToolOutcome(
                    ok=False,
                    payload={"error": "检索词里没有可检索的内容"},
                    summary="查制度：空向量",
                )
            rows = await self._retrieve_rows(
                query_text=text,
                query_embedding=embedding,
                top_k=wanted,
            )
            if not rows:
                return ToolOutcome(
                    ok=False,
                    payload={
                        "error": "制度库里没有找到相关条款",
                        "hint": "换一组更贴切的关键词再试一次；确实没有，就如实告诉用户制度里没有这条规定",
                    },
                    summary="查制度：0 片",
                )
            passages: list[dict[str, Any]] = []
            fresh: list[dict[str, Any]] = []
            for row in rows:
                chunk_id = str(row[0].id)
                if chunk_id in known:
                    passages.append(known[chunk_id])
                    continue
                payload = self._source_payload(
                    self._to_source(base + len(extra) + 1, row)
                )
                known[chunk_id] = payload
                extra.append(payload)
                fresh.append(payload)
                passages.append(payload)
            return ToolOutcome(
                ok=True,
                payload={
                    "count": len(passages),
                    "passages": [
                        {
                            "number": item["number"],
                            "doc_title": item["doc_title"],
                            "doc_version": item["doc_version"],
                            "content": item["content"],
                            "score": item["score"],
                        }
                        for item in passages
                    ],
                    "citation_hint": (
                        "回答里引用时写 [编号]（例如 [6]）；"
                        "数字、时限、金额门槛照抄 content 原文，不要换算或概括"
                    ),
                },
                summary=f"查制度 {len(passages)} 片（其中新查到 {len(fresh)} 片）",
                # 只把**新**的交给上层去合并：已合并过的再交一次会被去重，
                # 但把"新增"这件事说清楚，日志里才看得出这次到底多查到了什么
                sources=fresh,
            )

        return _search

    @staticmethod
    def _source_from_payload(payload: dict[str, Any]) -> Source:
        """把工具返回的片段载荷还原成领域层的 `Source`（`_source_payload` 的逆）。

        **容错而不是 `[...]` 直取**：这些载荷从 `agent_runs.trace`（JSONB）里读回来，
        历史记录可能缺字段 —— 缺了就给空值，让"引用编号还在、正文丢了"
        这种情形显示成一条空来源，而不是让整次提问 500。
        """
        return Source(
            number=int(payload.get("number") or 0),
            doc_id=str(payload.get("doc_id") or ""),
            doc_title=str(payload.get("doc_title") or ""),
            doc_version=int(payload.get("doc_version") or 0),
            chunk_no=int(payload.get("chunk_no") or 0),
            content=str(payload.get("content") or ""),
            score=float(payload.get("score") or 0.0),
            chunk_id=str(payload.get("chunk_id") or ""),
        )

    def _absorb_agent_sources(
        self, prepared: dict[str, Any], rows: list[dict[str, Any]]
    ) -> None:
        """把 Agent 查到的制度片段接到 `prepared["sources"]` 后面。

        接上去之后**下游全部自动生效**：`_finish` 的两层引用校验、落库的
        `sources`、`done.sources`、前端引用卡片 —— 都不需要为新工具加分支。
        这是把它设计成"来源"而不是"另一类文本"的唯一理由。
        """
        if not rows:
            return
        sources: list[Source] = list(prepared["sources"])
        known = {source.chunk_id for source in sources}
        for row in rows:
            chunk_id = str(row.get("chunk_id") or "")
            if not chunk_id or chunk_id in known:
                continue
            known.add(chunk_id)
            sources.append(self._source_from_payload(row))
        prepared["sources"] = sources

    async def _collect_agent(
        self, prepared: dict[str, Any], *, question: str, run_id: uuid.UUID | None = None
    ) -> tuple[str, list[dict[str, Any]], ModelUsage | None, str, uuid.UUID | None, int]:
        """非流式地把 Agent 跑完（`ask` 用它；`ask_stream` 那条路要逐步推给前端）。

        返回 `(answer, steps, usage, stop_reason, run_id)`。
        `run_id` 要回给边界层：非流式响应里带上它，客户端才能在中断后用同一个 id 续跑。

        ⚠️ **断点在这里必须真的落盘**：非流式没有 SSE 可断，
        但进程一样会在半路被杀 —— 所以同样走 `_agent_run` 生命周期
        （独立的检查点会话 + 每步 commit）。
        """
        assert self._purchase is not None and self._approval is not None  # noqa: S101
        actor = await self._principal_for(prepared)
        session = prepared["session"]

        pieces: list[str] = []
        steps: list[dict[str, Any]] = []
        usage: ModelUsage | None = None
        stop_reason = "answered"
        actual_run_id: uuid.UUID | None = run_id
        reused_steps = 0
        agent_sources: list[dict[str, Any]] = []
        resource_usage: dict[str, Any] = {}

        agent_prompt = select_prompt("agent")
        prepared["prompt_version"] = agent_prompt.version
        async with self._agent_run(
            session_id=session.id,
            actor_id=actor.id,
            question=question,
            run_id=run_id,
            prompt_version=agent_prompt.version,
        ) as (this_run_id, resume_from, checkpoint, run_version):
            actual_run_id = this_run_id
            if run_id is None:
                resume_from = await self._followup_resume_trace(
                    session_id=session.id, question=question
                )
            history = await self._recent_history(session_id=session.id)
            # 与流式那条路同一套：续跑记录预填编号 + 查制度检索器
            extra: list[dict[str, Any]] = _seeded_sources(resume_from)
            searcher = self._policy_searcher(prepared, extra=extra)

            async for item in run_agent(
                question=question,
                actor=actor,
                chat_model=self._chat,
                purchase=self._purchase,
                approval=self._approval,
                history=history,
                resume_from=resume_from,
                on_step=checkpoint,
                search_policy=searcher,
                system_prompt=agent_prompt.text,
                run_id=str(this_run_id),
                context_note=str(prepared.get("memory_note") or ""),
            ):
                if isinstance(item, AgentStep):
                    steps.append(
                        {
                            "round": item.round_no,
                            "kind": item.kind,
                            "detail": item.detail,
                            "call_id": item.call.id if item.call else None,
                            "tool": item.call.name if item.call else None,
                            "arguments": item.call.arguments if item.call else None,
                            # 与流式那条路同一个字段（见 `_answer_with_agent`）：
                            # 两条路的 `step` 形状必须一致，否则前端要写两套解析。
                            "confirmation": item.confirmation,
                            "model_tool_call_deltas": (
                                item.model_tool_call_deltas or None
                            ),
                        }
                    )
                    continue
                pieces.append(item.answer)
                usage = item.usage
                stop_reason = item.stop_reason
                resource_usage = dict(item.resource_usage)
                prepared["context_version"] = item.context_version
                agent_sources = list(item.sources)

            await self._finish_run(
                run_id=this_run_id,
                answer="".join(pieces),
                stop_reason=stop_reason,
                expected_version=run_version,
            )

        answer = "".join(pieces)
        # 与流式那条路**同一个动作**：把 `search_policy` 查到的原文接进 `prepared["sources"]`
        self._absorb_agent_sources(prepared, agent_sources)
        prepared["agent_resource_usage"] = resource_usage
        # ============================ 与流式那条路**同源**的回落 ============================
        # 一个工具都没调时：
        #   · 有依据（弱依据）**且 Agent 没给出实质回答** → 用制度片段生成回答
        #   · 没依据                                     → 那句确定性话术
        #
        # ⚠️ **"Agent 答了就别再叠一段"**：实测踩到 —— Agent 对制度问题给了一句
        # "制度中没有找到相关规定，无法直接回答…"（非空），这里再追加制度答案，
        # 同一个回答里就出现**两段互相矛盾的话**（"没规定" + "规定是…"）。
        # 用户看到的是系统自己在打架。
        #
        # 判据用长度阈值（`_NO_SUBSTANCE_LENGTH`）而不是「非空」：
        # Agent 常回一句"系统里没有查到"这种**半截话**，它也是非空的，
        # 但那不算"给出了回答"，此时正该由制度片段来答。
        #
        # ⚠️ 第一版只在**流式**那条路做了回落，于是非流式（curl 与集成测试打的
        # 偏偏是它）对这类真制度问题返回了**空回答** —— 比拒答还糟。
        # 两条路必须落在同一段逻辑上。
        # 提示词窃取已由前置守卫拒答，不能被制度回落覆盖。
        if (
            not agent_used_tools(steps)
            and direct_guard_answer(question) is None
            and prepared["decision"].use_model
        ):
            recorded: list[ModelUsage] = []
            streamed = "".join(
                [
                    piece
                    async for piece in self._answer_from_policy(
                        prepared, on_usage=recorded.append
                    )
                ]
            )
            if recorded:
                usage = recorded[-1]
            stop_reason = "fell_back_to_policy"
            answer = streamed.strip()
            if not answer:
                # 空回答比拒答更糟（页面上是一片空白）→ 换成那句标准话术
                answer = str(prepared["decision"].fallback_answer)
                stop_reason = "fell_back_to_policy_empty"

        return answer, steps, usage, stop_reason, actual_run_id, reused_steps

