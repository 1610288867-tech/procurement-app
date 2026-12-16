"""ask / ask_stream / 检索准备与回答组装（原 knowledge.py 逐字迁入）。"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

from app.application.agent import AgentStep, run_agent
from app.application.coordinators.auth import Principal
from app.application.coordinators.knowledge._core import KnowledgeOpsCore
from app.application.coordinators.knowledge._shared import (
    SMALLTALK_ANSWER,
    _seeded_sources,
    logger,
    model_error_event,
)
from app.application.ports import (
    ModelUsage,
)
from app.application.tools import agent_used_tools
from app.database import SessionFactory
from app.domain.agent_answer import direct_guard_answer
from app.domain.agent_context import select_recent_messages
from app.domain.agent_guards import needs_preview_and_policy, needs_request_list_and_policy
from app.domain.enums import AgentStopReason
from app.domain.grounded_answer import (
    NO_GROUNDING_ANSWER,
    GroundingDecision,
    Source,
    build_user_prompt,
    decide_grounding,
    exact_policy_answer,
    has_confident_grounding,
)
from app.domain.policy_support import NO_ATTRIBUTE_REASON, missing_attributes
from app.domain.prompts import select_prompt
from app.domain.query_rewrite import (
    is_smalltalk,
    needs_compound_agent,
    rewrite_retrieval_query,
)
from app.domain.rerank import RerankCandidate, rerank
from app.domain.retrieval_fusion import (
    CANDIDATE_MULTIPLIER,
    RRF_WEIGHTS,
    has_lexical_signal,
    normalize_query,
    reciprocal_rank_fusion,
)
from app.errors import BusinessError
from app.infrastructure.chat_models import LocalExtractiveChat
from app.infrastructure.repositories.knowledge_repo import KnowledgeRepository


class QAOpsMixin(KnowledgeOpsCore):
    # ------------------------------------------------------------------ 提问（核心）

    async def ask(
        self,
        *,
        user_id: uuid.UUID,
        question: str,
        session_id: uuid.UUID | None,
        actor: Principal | None = None,
        run_id: uuid.UUID | None = None,
    ) -> dict[str, Any]:
        """非流式提问：把整段回答拼好再返回（给 curl / 测试用）。

        与 `ask_stream` **共用同一段逻辑**（`_prepare`），
        所以两条路不会出现"流式说没依据、非流式却调了模型"这种不一致。

        ⚠️ 实测踩到：Agent 分流**只加在 `ask_stream` 里**时，
        非流式那条路会照旧回"制度中没有找到相关规定"，
        而 curl 与集成测试打的偏偏是非流式那条 ——
        表现是"功能明明写了却没有效果"。所以两条路的分流由
        `_should_use_agent` **同一个判据**给出。
        """
        prepared = await self._prepare(user_id=user_id, question=question, session_id=session_id)
        prepared["actor"] = actor
        draft_guidance = (
            None
            if is_smalltalk(question)
            else await self.handle_draft_guidance(prepared=prepared, question=question)
        )
        if draft_guidance is not None:
            prepared["sources"] = []
            return await self._finish(
                prepared,
                answer=draft_guidance.answer,
                used_model_override=False,
                citation_checks=False,
            )
        if is_smalltalk(question):
            prepared["sources"] = []
            return await self._finish(
                prepared,
                answer=SMALLTALK_ANSWER,
                used_model_override=False,
                citation_checks=False,
            )
        # 用量收在一个单元素列表里：闭包要**写回外层变量**，
        # 而 Python 的嵌套函数对不可变外层变量只能读（`nonlocal` 在这个作用域层级不好用）。
        captured: list[ModelUsage] = []

        model_started = time.perf_counter()

        if self._should_use_agent(prepared):
            (
                answer,
                steps,
                usage,
                stop_reason,
                run_id_used,
                reused_steps,
            ) = await self._collect_agent(prepared, question=question, run_id=run_id)
            model_ms = int((time.perf_counter() - model_started) * 1000)
            return await self._finish(
                prepared,
                answer=answer,
                model_ms=model_ms,
                usage=usage,
                agent_steps=steps,
                agent_stop_reason=stop_reason,
                agent_run_id=str(run_id_used) if run_id_used else None,
                reused_steps=reused_steps,
                used_model_override=(
                    False if direct_guard_answer(question) is not None else None
                ),
            )

        exact_answer = exact_policy_answer(question, prepared["sources"])
        if exact_answer is not None:
            answer = exact_answer
        elif not prepared["decision"].use_model:
            answer = str(prepared["decision"].fallback_answer)
        else:
            chunks: list[str] = []
            async for piece in self._chat.stream(
                system_prompt=prepared["system_prompt"],
                user_prompt=prepared["user_prompt"],
                sources=prepared["sources"],
                on_usage=captured.append,
            ):
                chunks.append(piece)
            answer = "".join(chunks)
        model_ms = int((time.perf_counter() - model_started) * 1000)
        return await self._finish(
            prepared,
            answer=answer,
            model_ms=model_ms,
            usage=captured[-1] if captured else None,
            used_model_override=False if exact_answer is not None else None,
        )

    async def _answer_from_policy(
        self,
        prepared: dict[str, Any],
        *,
        on_usage: Callable[[ModelUsage], None],
    ) -> AsyncIterator[str]:
        """用**已有的制度片段**生成回答（弱依据回落时走它）。

        ============================ 为什么抽成一个方法 ============================
        这是"制度问答"那条路原本的正文生成逻辑，现在有**两个调用点**：
        ① `ask_stream` 的正常制度问答分支；
        ② `_answer_with_agent` 的**弱依据回落**分支（Agent 一个工具都没调时）。

        两处各写一遍的代价实测过：回落分支第一版漏了这段，于是
        "采购金额超过十万元…"（0.597）与"廉洁从业禁止哪些行为？"（0.584）
        两条**真制度问题**返回了**空回答** —— 比原来的拒答还糟
        （拒答至少是明确的一句话）。同一个逻辑写两遍，就一定会有一遍是错的。
        """
        async for piece in self._chat.stream(
            system_prompt=prepared["system_prompt"],
            user_prompt=prepared["user_prompt"],
            sources=prepared["sources"],
            on_usage=on_usage,
        ):
            yield piece

    def _should_use_agent(self, prepared: dict[str, Any]) -> bool:
        """这次提问该走 Agent 还是走制度问答。

        ============================ 判据：**三档**，不是"有没有依据"两档 ============================
        实测（2026-10-15）业务数据问题与制度问题的 top_score **是重叠的**：
        "我提过哪些采购申请？"（业务）0.624，而"廉洁从业禁止哪些行为？"（制度）0.584 ——
        **业务那条比制度那条还高**。所以任何单点阈值都分不开这两类。

        既然分不开，就改看**答错的代价**：

            用制度片段回答业务数据问题 → 答非所问，且**看起来像回答**（最糟）
            让 Agent 去处理制度问题     → 它现在**有 `search_policy`** → 查真原文答

        ⚠️ 第二行是 2026-10-17 变的：加 `search_policy` **之前** Agent 没有查制度的工具，
        制度问题落到它手里只能诚实拒答（那算安全的一侧）。现在它能查了，
        中段交给它之后三种结局都对：

            只调业务工具 → 业务答案（引用规则按 Agent 轨迹豁免）
            调了 search_policy → 制度答案，且引用的编号**真实可校验**
            一个工具都没调 → 落回制度问答原本那条路（确定性）

        于是：

            score ≥ `strong_score`       → 制度问答（依据够硬，直接答）
            `min_score` ≤ score < 强阈值 → **先试 Agent**（三种结局都能收口）
            score < `min_score`          → 没依据（原有行为，不变）

        ⚠️ **代价**：顶分落在 [min, strong) 的**真制度问题**会多一轮模型往返
        （模型要先调一次 `search_policy`）—— 慢一点，但答案的依据是它自己查到的原文。

        `ask` 与 `ask_stream` **都调这一个方法** —— 判据只有一处，
        两条路不可能给出不同的结论。

        （没有工具依赖时**一律不走 Agent**，这一条是回归探针"接缝⑦"钉住的。）
        """
        if needs_preview_and_policy(str(prepared.get("question", ""))):
            return True
        if needs_request_list_and_policy(str(prepared.get("question", ""))):
            return True
        if exact_policy_answer(
            str(prepared.get("question", "")), prepared.get("sources", [])
        ):
            return False
        if not (
            self._chat.supports_tools
            and self._purchase is not None
            and self._approval is not None
        ):
            return False
        if needs_compound_agent(str(prepared.get("question", ""))):
            return True
        decision = prepared["decision"]
        if decision.use_model:
            # 有依据，但**够不够硬**是另一回事：不够硬就先让 Agent 试
            return not has_confident_grounding(
                prepared["sources"], strong_score=self._strong_score
            )
        # 没依据：Agent 是唯一还可能答得上来的路径（它去查真实业务数据）
        return True

    def _used_remote(self, decision: Any, *, agent_used: bool = False) -> bool:
        """这次回答有没有真的调用**远端模型**。

        ⚠️ 语义是"远端模型有没有被调用"，**不是**"要不要生成回答"。
        两者在本地兜底时分开：那时 `decision.use_model` 是 True（有依据、可以生成），
        但一次网络调用都没发生 —— 而 `used_model` 这个字段存在的意义，
        正是让"未调用模型"这件事在界面与日志里看得见（一条验收项）。
        实测踩到：把它写成 `decision.use_model`，那条验收项在本地兜底下永远显示错误。

        ============================ 第二个踩到的坑：Agent 走的是另一条路 ============================
        上面那个 `isinstance(self._chat, LocalExtractiveChat)` 判断**只覆盖 `stream()`**。
        Agent 走的是 `stream_turn()`，于是当 `decision.use_model` 是 False
        （检索没依据）而模型**确实被调用了**（去查业务数据）时，
        这个字段会返回 `False` —— **审计字段在说谎**。
        实测踩到：一个明明花了 4 秒模型时间的 Agent 回答，库里记的是"未调用模型"。

        所以调用方要把它知道的 Agent 事实传进来（`agent_used`）。
        """
        if agent_used:
            return True
        return decision.use_model and not isinstance(self._chat, LocalExtractiveChat)

    async def ask_stream(
        self,
        *,
        user_id: uuid.UUID,
        question: str,
        session_id: uuid.UUID | None,
        actor: Principal | None = None,
        run_id: uuid.UUID | None = None,
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        """流式提问：产出 `(事件名, 数据)`，由边界层翻成 SSE。

        ============================ 事件顺序（协议的一部分） ============================
            `meta`  → 会话 id、来源列表、是否调用模型、为什么
            `delta` → 正文片段（可能很多条；未调用模型时只有一条）
            `done`  → 结束（带落库后的消息 id）
            `error` → 出错（**不静默截断**）

        **`meta` 必须先发**（计划里专门点了这一条）：用户能在正文还没出来时就
        先看到引用来源，信任感强很多；反过来（先出正文再补来源）用户读完一段
        断言才发现没有出处，那时的体感是"它在编"。

        `sources` 在 `meta` 里给全，而不是等正文里的 `[n]` 出现再补 ——
        前端因此可以先把引用卡片渲染出来。
        """
        prepared = await self._prepare(
            user_id=user_id, question=question, session_id=session_id
        )
        # 把身份放进 `prepared`：Agent 分支要用它当**工具调用的权限来源**。
        # 它由边界层传下来（就是那个已登录用户），协调者不自己查 —— 见 `_principal_for`。
        prepared["actor"] = actor
        smalltalk = is_smalltalk(question)
        draft_guidance = (
            None
            if smalltalk
            else await self.handle_draft_guidance(prepared=prepared, question=question)
        )
        if smalltalk or draft_guidance is not None:
            prepared["sources"] = []
        sources: list[Source] = prepared["sources"]
        decision = prepared["decision"]
        # `used_model` 的语义是"**远端模型**有没有被调用"，不是"要不要生成回答"。
        # 两者的区别在本地兜底时体现出来：那时 `decision.use_model` 是 True
        # （有依据、可以生成），但**一次网络调用都没发生**。
        # 实测踩到：把它写成 `decision.use_model`，于是"未调用模型"这条
        # 验收项在本地兜底下永远显示成"已调用" —— 而它恰恰是要证明这件事的字段。
        #
        # ⚠️ **Agent 分流要先算**：Agent 回答的 `decision.use_model` 是 False
        # （检索没依据），但它**确实调用了模型**（去查业务数据）。
        # 如果这里照旧用 `decision`，`meta` 会告诉前端"未调用模型"，
        # 页面就会显示那个徽标 —— 而这是**一条验收项**，不能给它错的值。
        #
        # ⚠️ 但 `will_use_agent` **不等于"模型一定被使用"**（实测踩到）：
        # Agent 若**一个工具都没调**，`_answer_with_agent` 会退回本地兜底那句确定性话术
        # （模型答不了制度问题，见那边的说明）—— 那时采用的字**不是模型生成的**，
        # `used_model` 就该是 `False`。
        #
        # ============================ 预报 vs 事实 ============================
        # `meta` 必须**在正文之前**发出去（用户要先看到引用来源），所以它只能**预报**；
        # 而"模型到底有没有被采用"要到 Agent 跑完才知道 —— **预报不可能总对**。
        # 所以真相走 `done`：`done.used_model` 由 `_finish` 按事实算
        # （见那里 `agent_used_tools` 的说明）。前端拿 `done` 覆盖 `meta` 的预报。
        will_use_agent = (
            False
            if smalltalk or draft_guidance is not None
            else self._should_use_agent(prepared)
        )
        used_remote = self._used_remote(decision, agent_used=will_use_agent)
        yield (
            "meta",
            {
                "session_id": str(prepared["session"].id),
                "sources": [self._source_payload(source) for source in sources],
                "used_model": used_remote,
                "reason": (
                    "能力说明使用确定性话术，不调用模型"
                    if smalltalk
                    else self._reason(
                        decision,
                        used_remote=used_remote,
                        # 预报：这一刻只知道"会不会走 Agent"。**事实**在 `done` 里
                        # （那里 `agent_ran` 按轨迹判断，前端应以 `done` 为准）。
                        agent_ran=will_use_agent,
                    )
                ),
                "model": self._chat.name if used_remote else None,
            },
        )

        pieces: list[str] = []
        steps: list[dict[str, Any]] = []
        usage: ModelUsage | None = None

        def capture_usage(reported: ModelUsage) -> None:
            """模型报用量时收下它（流式接口只在最后一帧报，且**可能不报**）。"""
            nonlocal usage
            usage = reported

        # 模型耗时**只量这一段**：不含检索、不含落库。
        # 分开量的理由见 `chat_messages.retrieval_ms` 的注释 ——
        # 合起来只记一个"总耗时"就分不清该改检索还是该改模型。
        model_started = time.perf_counter()

        # ============================ 分流：见 `_should_use_agent` ============================
        # 判据只有一处 —— 这里与 `ask` 调的是同一个方法。
        # 复用上面已经算好的结果（同一个方法调两次虽然无害，但会让"判据只有一处"
        # 这句话在代码里看起来不成立）。
        if smalltalk:
            pieces.append(SMALLTALK_ANSWER)
            yield "delta", {"text": SMALLTALK_ANSWER}
        elif draft_guidance is not None:
            if draft_guidance.confirmation is not None:
                step = {
                    "round": 1,
                    "kind": "tool_call",
                    "detail": "已生成待确认建单提案",
                    "tool": "create_purchase_draft",
                    "confirmation": {
                        "action": draft_guidance.confirmation.payload.get("action"),
                        "proposal_id": draft_guidance.confirmation.payload.get(
                            "proposal_id"
                        ),
                        "draft": draft_guidance.confirmation.payload.get("draft"),
                        "confirmation_token": draft_guidance.confirmation.confirmation_token,
                    },
                }
                steps.append(step)
                yield "step", step
            yield "delta", {"text": draft_guidance.answer}
            pieces.append(draft_guidance.answer)
            result = await self._finish(
                prepared,
                answer="".join(pieces),
                used_model_override=False,
                citation_checks=False,
            )
            yield "done", {
                "message_id": result["message_id"],
                "citation_problems": result["citation_problems"],
                "support_problems": result["support_problems"],
                "support_rate": result["support_rate"],
                "sources": result["sources"],
                "prompt_tokens": result["prompt_tokens"],
                "completion_tokens": result["completion_tokens"],
                "estimated_cost_micros": result["estimated_cost_micros"],
            }
            return
        elif will_use_agent:
            async for event in self._answer_with_agent(
                prepared,
                question=question,
                model_started=model_started,
                run_id=run_id,
            ):
                yield event
            return

        exact_answer = exact_policy_answer(question, sources)
        if exact_answer is not None:
            yield "delta", {"text": exact_answer}
            pieces.append(exact_answer)
        elif not decision.use_model:
            yield "delta", {"text": decision.fallback_answer}
            pieces.append(decision.fallback_answer)
        else:
            try:
                async for piece in self._chat.stream(
                    system_prompt=prepared["system_prompt"],
                    user_prompt=prepared["user_prompt"],
                    sources=sources,
                    on_usage=capture_usage,
                ):
                    pieces.append(piece)
                    yield "delta", {"text": piece}
            except Exception as exc:  # noqa: BLE001
                # 明确告知，**不静默截断**：已经吐出去的部分保留（用户看到了什么就是什么），
                # 但必须有一条 error 让它知道后面还有内容没出来。
                # 这条例外**不吞**：它要被记进日志，否则线上"偶尔答一半"永远查不出来。
                await self._record_failure(prepared, reason=f"模型调用失败：{exc}")
                yield "error", model_error_event(exc)
                return
        model_ms = int((time.perf_counter() - model_started) * 1000)

        result = await self._finish(
            prepared,
            answer="".join(pieces),
            model_ms=model_ms,
            usage=usage,
            citation_checks=not smalltalk,
            used_model_override=False if exact_answer is not None else None,
        )
        yield "done", {
            "message_id": result["message_id"],
            "citation_problems": result["citation_problems"],
            # 支撑性问题也随 `done` 发给前端与评测脚本 ——
            # **评测脚本靠流式接口也能拿到指标**，不必为了统计再打一次非流式接口。
            "support_problems": result["support_problems"],
            "support_rate": result["support_rate"],
            # 来源随 `done` 再带一次（`meta` 里已经给过）：边界层要在**记账时**
            # 用它估算这次问答的 token 量，而 `meta` 事件早已流过。
            # 上下文的主体是这些片段（5 条 × 600 字 ≈ 3000 token），不是那句问题。
            "sources": result["sources"],
            # token 与成本也随 `done` 出去：**拿得到就用真实值**，
            # 拿不到就是 `None`（边界层会退化成估算上界去记配额）。
            "prompt_tokens": result["prompt_tokens"],
            "completion_tokens": result["completion_tokens"],
            "estimated_cost_micros": result["estimated_cost_micros"],
            "used_model": result["used_model"],
            "reason": result["reason"],
        }

    # ------------------------------------------------------------------ 内部

    async def _prepare(
        self,
        *,
        user_id: uuid.UUID,
        question: str,
        session_id: uuid.UUID | None,
    ) -> dict[str, Any]:
        """提问的**公共前半段**：存问题 → 检索 → 阈值判定 → 拼 Prompt。

        流式与非流式共用它，所以"要不要问模型"这个决定只有一处。
        """
        question = question.strip()
        if not question:
            raise BusinessError("问题不能为空", status_code=422, code="CHAT_QUESTION_EMPTY")
        if len(question) > 500:
            raise BusinessError(
                "问题过长（上限 500 字）", status_code=422, code="CHAT_QUESTION_TOO_LONG"
            )

        # 阶段 11：每次请求按当前生效版本取 Prompt（评测可覆盖到 V2）。
        grounded_prompt = select_prompt("grounded_answer")
        # 会话与用户问题的独立持久化边界（2026-12-05 P1）：get-or-create 会话
        # （含归属校验）→ 取上一轮上下文 → 写用户问题，三步在独立事务里立即提交。
        # 修复前它们随请求事务等到回答收尾才提交，客户端在流中途断开（停止/关页）
        # 会整体回滚——meta 里刚发给前端的 session_id 在库里并不存在，前端拿它
        # 继续提问就得到「会话不存在」。中止现在只回滚「回答」，未完成回答照旧
        # 不会伪装成 done（前端语义不变）。rewrite 在 seed 内执行是有意的：
        # 它取的「上一轮」必须早于本次问题入库（append 在 rewrite 之后）。
        seeded = await self._persist_session_seed(
            user_id=user_id, question=question, session_id=session_id
        )
        session = seeded["session"]
        rewritten = seeded["rewritten"]
        retrieval_question = rewritten.query
        if rewritten.used_context:
            logger.info(
                "检索 query 已按上一轮改写 reason=%s query=%s",
                rewritten.reason,
                retrieval_question,
            )

        # 检索耗时**把"算查询向量"也算进去**：真模型时这一步是检索的主要耗时
        # （一次 HTTP 往返 + 一次前向），不算进去的话
        # `retrieval_ms` 会显示成"1 毫秒"，让人以为检索很快、问题在别处。
        retrieval_started = time.perf_counter()
        query_embedding = (await self._embedder.embed([retrieval_question]))[0]
        if not any(query_embedding):
            # 全零向量：**只有哈希实现在"问题里一个词都没有"时会给出**（例如全是标点）。
            # 此时不检索 —— 全零向量与任何向量的余弦距离没有意义（NULL 或 1），
            # 排序结果不可解释。
            # ⚠️ 真模型不会返回全零向量，所以这个分支对它是死代码；
            # 保留它是因为"哈希 + 离线"仍是支持的配置（见 `LocalHashEmbedding`）。
            sources: list[Source] = []
        else:
            if has_lexical_signal(retrieval_question):
                # **混合检索**：语义通道找"意思像"的，词面通道（pg_trgm）找
                # "编号/专名/条款号对得上"的；两路名次用 RRF 相加（纯函数在
                # `domain/retrieval_fusion`）。为什么不是"先稠密再重排"：
                # 重排只能从已召回的那批里挑，而编号被向量看漏时它压根不在
                # 召回集里 —— 补不回来。
                dense_rows, lexical_rows = await self._knowledge.candidates_hybrid(
                    query_embedding=query_embedding,
                    query_text=normalize_query(retrieval_question),
                    top_k=self._top_k,
                    embedding_model=self._embedder.name,
                    source_key_prefix=self._source_prefix or None,
                )
                # 融合只改**顺序**，不改分数口径：`min_score` 是在余弦上标定的，
                # 拿融合分去过阈值会把正常问题成批拒掉（实测：误拒答 21 条）。
                fused = reciprocal_rank_fusion(
                    [
                        [str(chunk.id) for chunk, _doc, _cosine in dense_rows],
                        [str(chunk.id) for chunk, _doc, _cosine in lexical_rows],
                    ],
                    # 词面那一路只给一个小权重：它的名次在中文短问句上接近随机，
                    # 等权会把稠密正确的第 1 名压下去（实测 MRR 0.943 → 0.787）。
                    weights=RRF_WEIGHTS,
                )
                by_id = {
                    str(chunk.id): (chunk, doc, cosine)
                    for chunk, doc, cosine in [*dense_rows, *lexical_rows]
                }
                # ============================ 重排（阶段 7.2）============================
                # 先取**候选池**（top_k × 4 = 20），重排完再截到 top_k。
                # 只在 `fused` 上重排 = 只改顺序，不增删候选：
                # 目标片段不在池里时，重排补不回来（那是召回问题，不是排序问题）。
                #
                # 阈值语义**没有变**：`sources` 的 score 仍是余弦，
                # `decide_grounding` / `has_confident_grounding` 都取 max —— 顺序不影响判定。
                pool = fused[: min(len(fused), self._top_k * CANDIDATE_MULTIPLIER)]
                candidates = [
                    RerankCandidate(
                        chunk_id=chunk_id,
                        content=by_id[chunk_id][0].content,
                        doc_title=by_id[chunk_id][1].title,
                        chunk_no=by_id[chunk_id][0].chunk_no,
                        cosine=by_id[chunk_id][2],
                        rank=rank,
                    )
                    for rank, (chunk_id, _score) in enumerate(pool, start=1)
                ]
                ordered = rerank(retrieval_question, candidates)
                rows = [by_id[item.chunk_id] for item in ordered[: self._top_k]]
            else:
                rows = [
                    (chunk, doc, 1.0 - distance)
                    for chunk, doc, distance in await self._knowledge.search_chunks(
                        query_embedding=query_embedding,
                        top_k=self._top_k,
                        # 只检索**当前模型**算的向量：混着检索的结果不可比（见仓库说明）
                        embedding_model=self._embedder.name,
                        # 空串 → None（= 不限范围）。**只有评测会把它设成 `EVAL-`**：
                        # 门禁的分母必须固定，否则语料增长会被误读成检索退化。
                        source_key_prefix=self._source_prefix or None,
                    )
                ]
            sources = [self._to_source(index, row) for index, row in enumerate(rows, start=1)]
        retrieval_ms = int((time.perf_counter() - retrieval_started) * 1000)

        decision = decide_grounding(sources, min_score=self._min_score)
        if decision.use_model:
            # **答前核对条文**（阶段 4.4）：问的是"比例/年限/品牌"这类量化属性，
            # 而检索到的片段里没有它 —— 说明命中的是"同一个话题"，不是"这一条"。
            # 此时调模型只会得到一段编得像真的数字（实测 near_miss 0/5）。
            missing = missing_attributes(question, [source.content for source in sources])
            if missing:
                decision = GroundingDecision(
                    use_model=False,
                    fallback_answer=NO_GROUNDING_ANSWER,
                    reason=(
                        f"{NO_ATTRIBUTE_REASON}（缺：{'、'.join(missing)}），未调用模型"
                    ),
                )
        return {
            "session": session,
            "question": question,
            "retrieval_ms": retrieval_ms,
            "sources": sources,
            "decision": decision,
            # 排障/评测用：这次检索实际用了哪句 query、为什么改写。
            # **不放进 API 响应**：用户看到的是自己的原话；改写只是内部检索细节。
            "retrieval_query": retrieval_question,
            "rewrite_reason": rewritten.reason,
            # 阶段 11：这一轮实际用的 Prompt 文本与版本；最终落库到消息。
            "system_prompt": grounded_prompt.text,
            "prompt_version": grounded_prompt.version,
            "user_prompt": build_user_prompt(question, sources) if sources else "",
        }

    async def _persist_session_seed(
        self,
        *,
        user_id: uuid.UUID,
        question: str,
        session_id: uuid.UUID | None,
    ) -> dict[str, Any]:
        """会话与用户问题的独立持久化边界（2026-12-05 P1 修复）。

        用独立事务重放「get-or-create 会话（含归属校验）→ 取上一轮上下文 →
        写用户问题」并立即提交；请求事务此后只负责「回答」部分——客户端中止
        回滚的只是回答，会话与用户问题已经可靠落库。

        返回的 session 对象来自独立会话（expire_on_commit=False，不失效），
        后续只读其 id 等已加载属性。
        """
        async with SessionFactory() as seed_session:
            seed_repo = KnowledgeRepository(seed_session)
            session = await self._ensure_session(
                user_id=user_id,
                session_id=session_id,
                question=question,
                repo=seed_repo,
            )
            rewritten = rewrite_retrieval_query(
                question, await self._rewrite_context(session_id=session.id)
            )
            seq = await seed_repo.next_seq(session.id)
            await seed_repo.append_message(
                session_id=session.id, role="USER", content=question, seq=seq
            )
            await seed_session.commit()
        return {"session": session, "rewritten": rewritten}

    def _reason(
        self, decision: Any, *, used_remote: bool, agent_ran: bool = False
    ) -> str:
        """给人和日志看的一句话：为什么是这个回答方式。

        四种情况要说得出区别，否则排障时分不清"没检索到"、"阈值太高"、
        "用的是兜底而不是模型"、"走了 Agent 但没用工具" —— 它们的修法完全不同。
        """
        if agent_ran and not used_remote:
            # Agent 跑过、但一个工具都没调（于是退回本地兜底那句确定性话术）。
            # ⚠️ 不特判这一种的话，这里会回 `decision.reason`（"检索结果为空"之类）——
            # 那句话对制度问答是对的，对 Agent 却是**指错方向**：
            # 真正发生的是"模型答不了这个问题、也没去查数据"。
            return "已交给 Agent 处理，但它没有调用任何工具；本次用本地兜底回答"
        if not decision.use_model:
            return decision.reason
        if used_remote:
            return decision.reason
        return f"{decision.reason}；本次用**本地兜底**整理原文，未调用远端模型"

    def _to_source(self, number: int, row: tuple[Any, Any, float]) -> Source:
        """检索结果 → 领域层的 `Source`。

        **相似度 = 1 − 余弦距离**（唯一的换算处）：SQL 按**距离升序**排，
        而对外给的是**分数越高越相关**。把换算只留在这里，
        排序与分数就不会各写一遍、各错一次。

        `max(0.0, ...)`：浮点误差可能让相等的向量算出 `1e-16` 的距离，
        于是分数变成 `0.9999999999`；反过来也可能出现略大于 1 的值。
        夹到 `[0, 1]` 让"分数"这个数在界面上始终可解释。
        """
        chunk, doc, cosine = row
        return Source(
            number=number,
            doc_id=str(doc.id),
            doc_title=doc.title,
            doc_version=doc.version,
            chunk_no=chunk.chunk_no,
            content=chunk.content,
            # **分数只用余弦**：`min_score` 是在余弦上标定的；混合检索的 RRF 名次
            # 只参与排序（见检索分支注释）。两条路径在这里汇合，口径只有一处。
            score=max(0.0, min(1.0, cosine)),
            # 片段主键随来源一起带出去：**评测的锚点**（见 `Source.chunk_id`）。
            # 界面上用不到它，但少带它评测就没法判"期望的那一片有没有被检索到"。
            chunk_id=str(chunk.id),
        )

    @staticmethod
    def _source_payload(source: Source) -> dict[str, Any]:
        return {
            "number": source.number,
            "doc_id": source.doc_id,
            "doc_title": source.doc_title,
            "doc_version": source.doc_version,
            "chunk_no": source.chunk_no,
            "chunk_id": source.chunk_id,
            "content": source.content,
            "score": round(source.score, 4),
        }

    async def _answer_with_agent(
        self,
        prepared: dict[str, Any],
        *,
        question: str,
        model_started: float,
        run_id: uuid.UUID | None = None,
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        """走 Agent：让模型自己决定调哪些工具，再把结果拼成回答。

        ============================ 这里的三条纪律 ============================
        ① **身份只有一个来源**：`Principal` 由调用方（边界层）传下来，
           与 HTTP 请求里那个是同一份数据 —— 工具因此继承调用者的权限范围，
           不存在"两处身份可能不一致"的空间；
        ② **工具步骤实时推给前端**（`step` 事件）：用户想知道"它在干什么"，
           而"转圈 20 秒然后一次性给答案"会让人以为卡住了；
        ③ **引用校验照旧跑**：Agent 的回答可能引用制度片段（它没有检索结果，
           但可能凭记忆说起制度），所以 `_finish` 的两层校验**一次都不能少**。

        ============================ M12++：先发 run_id，再跑 ============================
        第一个 SSE 事件是 `step`，但我们在跑之前就知道 `run_id` 了 ——
        所以把它放进**最早的** `step` 事件的一个字段里不合适（`step` 的形状是固定的）。
        改成：`run_id` 随 `done` 事件回去（那是权威值），
        而**前端要续跑时是自己带 `run_id` 进来的**（`POST /chat {run_id}`），
        所以它不需要从流里拿 —— 流里回传只是为了排障与前端显示。
        """
        assert self._purchase is not None and self._approval is not None  # noqa: S101
        actor = await self._principal_for(prepared)
        session = prepared["session"]
        #: 弱依据回落那条路要用到它（见下面 `not agent_used_tools` 那个分支）
        decision = prepared["decision"]
        #: 回落时会**新调一次模型**，用量收在这里（与 Agent 那次的用量分开：
        #: 混在一起会让"这次花了多少"对不上任何一次调用）
        fallback_usage: list[ModelUsage] = []

        pieces: list[str] = []
        steps: list[dict[str, Any]] = []
        usage: ModelUsage | None = None
        stop_reason = AgentStopReason.ANSWERED.value
        rounds = 0
        reused = 0
        actual_run_id = run_id
        #: `search_policy` 产出、还没并进 `prepared["sources"]` 的制度片段
        agent_sources: list[dict[str, Any]] = []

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
            # 短期记忆：同一会话里最近几轮（见 `_recent_history` 的说明）
            history = await self._recent_history(session_id=session.id)
            if agent_prompt.version == "v4":
                history = select_recent_messages(history, max_messages=4)
            # 查制度工具（`search_policy`）的检索器。`extra` 由续跑记录**预填**：
            # 上次已经查过的片段必须占着它原来的引用编号，否则这次新查的片段
            # 会和旧编号撞车（模型引用的 `[6]` 会指到另一片原文）。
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
            ):
                if isinstance(item, AgentStep):
                    steps.append(
                        {
                            "round": item.round_no,
                            "kind": item.kind,
                            "detail": item.detail,
                            "tool": item.call.name if item.call else None,
                            # 写工具预检出的待确认提案（没有就是 None）。
                            # 前端靠它渲染"确认创建"按钮 —— 只给摘要文本的话，
                            # 用户找不到确认入口（而那正是这条链的最后一步）。
                            "confirmation": item.confirmation,
                        }
                    )
                    # 实时推给前端。`tool_call` 与 `tool_result` 分开是两个有用的信号：
                    # "正在查"与"查到了"—— 后者才是用户等的那一下。
                    yield "step", steps[-1]
                    continue
                # AgentResult
                pieces.append(item.answer)
                usage = item.usage
                stop_reason = item.stop_reason
                rounds = item.rounds
                reused = item.reused_steps
                agent_sources = list(item.sources)

            # 跑到这里说明循环正常结束（没有异常、生成器没被关）→ 记为 FINISHED。
            # 用 `RUN_FINISHED` 而不是"删掉这次运行"：**修完的记录本身是证据**
            # （"它跑过、跑到哪、怎么停的"），也是前端列出历史的来源。
            await self._finish_run(
                run_id=this_run_id,
                answer="".join(pieces),
                stop_reason=stop_reason,
                expected_version=run_version,
            )

        # `search_policy` 查到的原文**接在** `prepared["sources"]` 后面：
        # 编号是检索器分配好的，所以从这里往后两层引用校验、落库、前端引用卡片
        # 全都自动生效 —— 不需要在 `_finish` 里加任何分支。
        self._absorb_agent_sources(prepared, agent_sources)

        # ============================ 一个工具都没调 → 退回确定性话术（实测踩到）============================
        # **模型没有查制度的工具**（4 个工具全是业务数据类），所以"制度里有没有这条规定"
        # 它答不了 —— 而它不会说自己答不了，只会给一句半截的"系统里没有查到"。
        # 那条路**绕过了本地兜底那句确定性话术**（"制度中没有找到相关规定"），
        # 于是同一个问题在不同后端配置下给出**两套不同的回答**：
        # 没配模型时是那句标准话术，配了模型（Agent 打开）时变成模型随口一句。
        #
        # 判据是"**真的调过工具吗**"：调了工具 = 这次回答的依据来自业务数据，用它；
        # 一个都没调 = 它接不了这个问题 → 走原来那条确定性路径（含 `decide_grounding` 的判定），
        # 与没有 Agent 时的行为**完全一致**。
        #
        # ⚠️ 这同时修掉一个**不一致**：`meta` 事件按"将会走 Agent"报 `used_model=True`，
        # 而 `_finish` 按"模型是否真的被调用"算 —— 一个没调工具的回答会让两者说法相反，
        # 页面于是不显示「未调用模型」徽标、回答却又是本地兜底的原话。
        # 退回确定性路径之后，两条路都不再调用模型，`meta` 与落库结果一致。
        # 提示词窃取已由前置守卫拒答，不能被制度回落覆盖。
        if not agent_used_tools(steps) and direct_guard_answer(question) is None:
            # ============================ M12++：**弱依据**要落回制度问答，而不是一句拒答 ============================
            # 三档判据（见 `_should_use_agent`）会把"依据不够硬"的问题先交给 Agent 试。
            # 而 Agent**没有查制度的工具**，所以一个工具都没调是**正常结果** ——
            # 这时该做的是**回到制度问答那条原本的路**（用已有片段流式回答），
            # 不是回一句"制度中没有找到相关规定"（那会把本来答得上来的
            # 0.597 / 0.584 那批真制度问题直接变成拒答）。
            #
            # 未配模型或本来就没依据时没有"原本那条路"可回 → 仍是那句标准话术。
            #
            # ⚠️ **刻意判"用不用 Agent 的答案"，而不是"Agent 答得好不好"**（实测踩到）：
            # 中途试过"Agent 的回答够长 (>16 字) 就用它的" —— 那条启发式**不稳**：
            # 同一类问题，Agent 有时回 7 字（"系统里没有查到"）、有时回 21 字
            # （"系统里没有查到关于廉洁从业禁止行为的信息。"），
            # 于是同一批真制度问题**时而答对、时而答"没查到"**。
            #
            # 判据要**确定性**：Agent 没调工具 ⇒ 它对这次回答**没有贡献任何依据** ⇒
            # 那就用制度片段答（这些问题的路由本来就是为制度问答准备的）。
            # 代价与收益都摆在这里：Agent 偶尔给出的一句"没查到"会被丢弃 ——
            # 那正是想要的（它没有依据，而制度片段有）。
            #
            # ⚠️ 那代价的另一面：**弱依据里的业务数据问题**（例如"我提过哪些采购申请？"
            # 0.624）也会被这样丢掉。根因是"检索分不出这两类问题"
            # （见 `_should_use_agent` 的实测分数），结构性缺口 ——
            # 彻底解法是给 Agent 一个**查制度的工具**（那它就什么都能答），
            # 而不是继续调阈值。
            # ✅ **2026-10-17 已补**：那个工具就是 `search_policy`
            # （见 `_policy_searcher`）。它调了工具就不会走到这里；
            # 走到这里只剩一种情形 —— 模型对制度问题**一个工具都没调**，
            # 此时用制度片段答本来就是对的。
            if decision.use_model and not agent_used_tools(steps):
                streamed = False
                try:
                    async for piece in self._answer_from_policy(
                        prepared, on_usage=fallback_usage.append
                    ):
                        streamed = True
                        pieces.append(piece)
                        yield "delta", {"text": piece}
                except Exception as exc:  # noqa: BLE001
                    await self._record_failure(prepared, reason=f"模型调用失败：{exc}")
                    yield "error", model_error_event(exc)
                    return
                model_ms = int((time.perf_counter() - model_started) * 1000)
                result = await self._finish(
                    prepared,
                    answer="".join(pieces),
                    model_ms=model_ms,
                    usage=fallback_usage[-1] if fallback_usage else usage,
                    # ⚠️ 传 False：Agent 一个工具都没调，**这次回答的依据是制度片段**、
                    # 不是 Agent 查到的业务数据。轨迹照旧落库（它是诊断信息）。
                    agent_used=False,
                    agent_steps=steps,
                    agent_stop_reason=AgentStopReason.FELL_BACK_TO_POLICY.value,
                    agent_run_id=str(actual_run_id) if actual_run_id else None,
                )
                # ============================ 空回答是**必须拦住**的那种失败 ============================
                # 实测踩到：回落分支第一版没接这段逻辑，两条真制度问题返回了**空正文**。
                # 空回答比"拒答"更糟 —— 页面上一片空白，用户不知道是没查到还是坏了。
                # 所以这里判"一个字都没吐出来"，就换成那句确定性的标准话术。
                if not streamed or not "".join(pieces).strip():
                    empty_fallback = str(decision.fallback_answer)
                    yield "delta", {"text": empty_fallback}
                    result = await self._finish(
                        prepared,
                        answer=empty_fallback,
                        model_ms=model_ms,
                        usage=fallback_usage[-1] if fallback_usage else usage,
                        agent_used=False,
                        agent_steps=steps,
                        agent_stop_reason=AgentStopReason.FELL_BACK_TO_POLICY_EMPTY.value,
                        agent_run_id=str(actual_run_id) if actual_run_id else None,
                    )
                yield "done", self._done_payload(
                    result,
                    rounds=rounds,
                    stop_reason=AgentStopReason.FELL_BACK_TO_POLICY.value,
                    run_id=actual_run_id,
                    reused_steps=reused,
                )
                return

            # 判据与说明在 `_settle_agent_answer`（非流式那条路也走它）
            fallback = str(prepared["decision"].fallback_answer)
            yield "delta", {"text": fallback}
            model_ms = int((time.perf_counter() - model_started) * 1000)
            # ⚠️ `_finish` 里 `agent_used` 必须传"**真的调过工具**"而不是"走过 Agent 路径"：
            # 走这条兜底分支时**没有任何模型输出被采用**，落库的 `used_model` 就该是 `False` ——
            # 与 `prepared["decision"]`（本地兜底）的说法一致。
            result = await self._finish(
                prepared,
                answer=fallback,
                model_ms=model_ms,
                usage=usage,
                agent_steps=steps,
                agent_stop_reason=stop_reason,
                agent_run_id=str(actual_run_id) if actual_run_id else None,
            )
            yield "done", self._done_payload(
                result,
                rounds=rounds,
                stop_reason=stop_reason,
                run_id=actual_run_id,
                reused_steps=reused,
            )
            return

        answer = "".join(pieces)
        yield "delta", {"text": answer}

        model_ms = int((time.perf_counter() - model_started) * 1000)
        result = await self._finish(
            prepared,
            answer=answer,
            model_ms=model_ms,
            usage=usage,
            agent_steps=steps,
            agent_stop_reason=stop_reason,
            agent_run_id=str(actual_run_id) if actual_run_id else None,
            used_model_override=(
                False if direct_guard_answer(question) is not None else None
            ),
        )
        yield "done", self._done_payload(
            result,
            rounds=rounds,
            stop_reason=stop_reason,
            run_id=actual_run_id,
            reused_steps=reused,
        )

    @staticmethod
    def _done_payload(
        result: dict[str, Any],
        *,
        rounds: int,
        stop_reason: str,
        run_id: uuid.UUID | None = None,
        reused_steps: int = 0,
    ) -> dict[str, Any]:
        """Agent 两条出口（用到工具 / 没用工具）**共用的 `done` 事件体**。

        抽出来是为了让两个出口的字段**不可能漂移** —— 它们是同一个协议事件，
        少一个字段或改一个名字，前端就要有两套解析。
        """
        return {
            "message_id": result["message_id"],
            "citation_problems": result["citation_problems"],
            "support_problems": result["support_problems"],
            "support_rate": result["support_rate"],
            "sources": result["sources"],
            "prompt_tokens": result["prompt_tokens"],
            "completion_tokens": result["completion_tokens"],
            "estimated_cost_micros": result["estimated_cost_micros"],
            #: **`used_model` 的权威值**（事实，不是预报）。
            #: `meta` 里那个是发正文之前的预报，可能在 Agent 没调工具时偏乐观；
            #: 这里的是 `_finish` 按"模型有没有真的被采用"算出来的，前端应以它为准。
            "used_model": result["used_model"],
            #: 为什么没调用模型 —— 同样以 `done` 为准（与 `used_model` 配对）
            "reason": result["reason"],
            #: **这次 Agent 运行的 id**（M12++）。前端拿它在中断后用
            #: `POST /chat {run_id}` 续跑 —— 续跑时已跑过的步骤不会重新执行。
            "agent_run_id": str(run_id) if run_id else None,
            #: 这次**复用了多少步**已记录的结果（0 = 全新执行）。
            #: 要发出去：续跑到底有没有生效，判据就是它非零 ——
            #: 否则"续跑"这件事只能靠日志猜。
            "agent_reused_steps": reused_steps,
            # Agent 专属信息：轮次与停止原因。**要发出去** ——
            # 它是"这次为什么停了"的唯一线索（超时？轮次用完？工具一直失败？），
            # 而这些情况的用户体感都是"没答好"，不给原因就没法归因。
            "agent_rounds": rounds,
            "agent_stop_reason": stop_reason,
        }

    @staticmethod
    def _settle_agent_answer(
        prepared: dict[str, Any], *, answer: str, steps: list[dict[str, Any]]
    ) -> tuple[str, list[dict[str, Any]]]:
        """**已不再被调用**（M12++ 起两条路各自内联了更完整的回落）。

        ============================ 为什么留着它 ============================
        它是"一个工具都没调 → 换成确定性话术"这条判据**最初的定义处**，
        也是这个项目里被反复引用的一个教训的现场：

            模型没有查制度的工具 → 它答不了制度问题 → 但它不会承认，
            只会给一句半截的"系统里没有查到" → **绕过了那句标准拒答**，
            于是同一个问题在"配了模型"和"没配模型"下给出两套回答。

        那个缺陷的**形态**比结论更有价值，所以实现留着当参照。
        真正在跑的逻辑是 `_answer_with_agent` 与 `_collect_agent` 里那两段 ——
        它们比这里多一件重要的事：**弱依据时回落去用制度片段回答**，
        而不是一律换成拒答（否则 0.597 / 0.584 那批真制度问题会变成拒答）。

        ⚠️ **不要再把它接回调用链**：它的行为（一律拒答）已经被判定为
        对弱依据场景是错的。要改回落逻辑，改那两处。
        """
        if agent_used_tools(steps):
            return answer, steps
        return str(prepared["decision"].fallback_answer), steps

    async def _principal_for(self, prepared: dict[str, Any]) -> Principal:
        """取回调用者身份（**工具的权限来源**）。

        ============================ 为什么由调用方传入，而不是在这里查 ============================
        边界层手里已经有 `CurrentUser`（就是那个已登录用户）。在这里再按
        `session.user_id` 反查一次是**多余的数据库往返**，而且引入一个隐患：
        反查结果与边界层手里那个如果因为任何原因不同，工具就会以**另一个身份**
        执行 —— 而"权限来源必须唯一"是这一整块设计的根。

        所以规则是：**谁发起提问，谁把身份交下来**；协调者不自己猜。
        """
        actor = prepared.get("actor")
        if actor is None:
            raise BusinessError(
                "取不到当前用户身份，无法执行工具调用",
                status_code=500,
                code="AGENT_NO_PRINCIPAL",
            )
        return actor

