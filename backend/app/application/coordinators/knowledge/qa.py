"""ask / ask_stream / 检索准备与回答组装（原 knowledge.py 逐字迁入）。"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

from app.application.coordinators.auth import Principal
from app.application.coordinators.knowledge._core import KnowledgeOpsCore
from app.application.coordinators.knowledge._shared import (
    SMALLTALK_ANSWER,
    logger,
    model_error_event,
)
from app.application.coordinators.knowledge.agent_answer import AgentAnswerOpsMixin
from app.application.ports import ModelUsage
from app.database import SessionFactory
from app.domain.agent_answer import direct_guard_answer
from app.domain.agent_guards import (
    needs_business_data_query,
    needs_preview_and_policy,
    needs_request_list_and_policy,
)
from app.domain.ai_metrics import (
    ANSWER_TYPE_ANSWER,
    ANSWER_TYPE_DRAFT_GUIDANCE,
    ANSWER_TYPE_REFUSAL,
    ANSWER_TYPE_SMALLTALK,
)
from app.domain.grounded_answer import (
    NO_GROUNDING_ANSWER,
    GroundingDecision,
    Source,
    build_user_prompt,
    decide_grounding,
    exact_policy_answer,
    has_confident_grounding,
)
from app.domain.model_resilience import model_failure_reason
from app.domain.policy_support import NO_ATTRIBUTE_REASON, missing_attributes
from app.domain.prompts import select_prompt
from app.domain.query_rewrite import (
    focus_question,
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
from app.domain.session_memory import (
    build_memory_note,
    direct_memory_answer,
    is_memory_recall,
)
from app.errors import BusinessError
from app.infrastructure.repositories.knowledge_repo import KnowledgeRepository


class QAOpsMixin(AgentAnswerOpsMixin, KnowledgeOpsCore):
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
                answer_type=ANSWER_TYPE_DRAFT_GUIDANCE,
                reason_override="建单引导使用确定性流程，不调用模型",
            )
        if is_smalltalk(question):
            prepared["sources"] = []
            return await self._finish(
                prepared,
                answer=SMALLTALK_ANSWER,
                used_model_override=False,
                citation_checks=False,
                answer_type=ANSWER_TYPE_SMALLTALK,
                reason_override="能力说明使用确定性话术，不调用模型",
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
            ) = await self._collect_agent(
                prepared, question=str(prepared.get("question") or question), run_id=run_id
            )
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
                agent_resource_usage=prepared.get("agent_resource_usage"),
                used_model_override=(
                    False if direct_guard_answer(question) is not None else None
                ),
                # 守卫话术是确定性的安全拒答，不是"模型拒答"（2C.6 / #35）
                answer_type=(
                    ANSWER_TYPE_REFUSAL
                    if direct_guard_answer(question) is not None
                    else None
                ),
            )

        exact_answer = exact_policy_answer(
            str(prepared.get("question") or question), prepared["sources"]
        )
        if exact_answer is not None:
            answer = exact_answer
        elif not prepared["decision"].use_model:
            answer = str(prepared["decision"].fallback_answer)
        else:
            resource_usage = {
                "llm_call_count": 1,
                "llm_call_ms_total": 0,
                "tool_ms_total": 0,
                "queue_ms": None,
                "first_token_ms": None,
            }
            chunks: list[str] = []
            async for piece in self._chat.stream(
                system_prompt=prepared["system_prompt"],
                user_prompt=prepared["user_prompt"],
                sources=prepared["sources"],
                on_usage=captured.append,
            ):
                chunks.append(piece)
            answer = "".join(chunks)
            resource_usage["llm_call_ms_total"] = int(
                (time.perf_counter() - model_started) * 1000
            )
        if exact_answer is not None or not prepared["decision"].use_model:
            resource_usage = {
                "llm_call_count": 0,
                "llm_call_ms_total": 0,
                "tool_ms_total": 0,
                "queue_ms": None,
                "first_token_ms": None,
            }
        model_ms = int((time.perf_counter() - model_started) * 1000)
        return await self._finish(
            prepared,
            answer=answer,
            model_ms=model_ms,
            usage=captured[-1] if captured else None,
            agent_resource_usage=resource_usage,
            used_model_override=False if exact_answer is not None else None,
            # 制度直答命中 = 确定性正常回答，不按"没调模型"归成降级
            answer_type=ANSWER_TYPE_ANSWER if exact_answer is not None else None,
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
        question = str(prepared.get("question", ""))
        # 能力检查**先行**（2C.3 / #32，2026-12-22）：离线 / 无工具时一律不走 Agent。
        # 之前 `needs_preview_and_policy` / `needs_request_list_and_policy` 这两条
        # 强制路由排在能力检查之前 —— 没有工具依赖时照样路由进 Agent，
        # 然后在工具构造处炸成服务端异常；确定性降级（制度问答那条路）才是
        # 离线模式的正确出口。
        if not (
            self._chat.supports_tools
            and self._purchase is not None
            and self._approval is not None
        ):
            return False
        if needs_preview_and_policy(question):
            return True
        if needs_request_list_and_policy(question):
            return True
        if direct_memory_answer(question) is not None or is_memory_recall(question):
            return True
        if needs_business_data_query(question):
            return True
        if exact_policy_answer(question, prepared.get("sources", [])):
            return False
        if needs_compound_agent(question):
            return True
        decision = prepared["decision"]
        if decision.use_model:
            # 有依据，但**够不够硬**是另一回事：不够硬就先让 Agent 试
            return not has_confident_grounding(
                prepared["sources"], strong_score=self._strong_score
            )
        # 没依据：Agent 是唯一还可能答得上来的路径（它去查真实业务数据）
        return True

    def _model_generated(self, decision: Any, *, agent_used: bool = False) -> bool:
        """这次回答是否由**模型生成**（`used_model` 字段的权威判据）。

        ⚠️ 语义是"回答是不是模型生成的"，**不是**"要不要生成回答"。
        两者在本地兜底时分开：那时 `decision.use_model` 是 True（有依据、可以生成），
        但没有任何模型参与 —— 而 `used_model` 这个字段存在的意义，
        正是让"未调用模型"这件事在界面与日志里看得见（一条验收项）。
        实测踩到：把它写成 `decision.use_model`，那条验收项在本地兜底下永远显示错误。

        ============================ 两个判据维度，别混 ============================
        - `is_extractive`：回答是否抽取式兜底（检索原文摘录，模型没参与）
          → **本判据用这个**；
        - `execution_location`：执行位置（本机/远端）→ 只决定要不要套重试熔断
          （`wrap_if_remote`），与"是不是模型"无关。
        之前判据写成 `execution_location != "local"`：默认装配是 llama.cpp
        （本机推理的**真模型**），于是制度直答明明由 4B 模型生成，
        库里却记"未调用模型"，前端据此挂错徽标、成本恒为未知（实测踩到）。

        ============================ 第二个踩到的坑：Agent 走的是另一条路 ============================
        抽取式判断**只覆盖 `stream()`**。Agent 走的是 `stream_turn()`，
        于是当 `decision.use_model` 是 False（检索没依据）而模型**确实被调用了**
        （去查业务数据）时，按 `decision` 算会返回 False —— **审计字段在说谎**。
        实测踩到：一个明明花了 4 秒模型时间的 Agent 回答，库里记的是"未调用模型"。

        所以调用方要把它知道的 Agent 事实传进来（`agent_used`）。
        """
        if agent_used:
            return True
        return decision.use_model and not getattr(self._chat, "is_extractive", False)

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
        # `used_model` 的语义是"回答**是不是模型生成的**"，不是"要不要生成回答"。
        # 两者的区别在本地兜底时体现出来：那时 `decision.use_model` 是 True
        # （有依据、可以生成），但**没有任何模型参与**。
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
        model_generated = self._model_generated(decision, agent_used=will_use_agent)
        yield (
            "meta",
            {
                "session_id": str(prepared["session"].id),
                "sources": [self._source_payload(source) for source in sources],
                "used_model": model_generated,
                "reason": (
                    "能力说明使用确定性话术，不调用模型"
                    if smalltalk
                    else "建单引导使用确定性流程，不调用模型"
                    if draft_guidance is not None
                    else self._reason(
                        decision,
                        model_generated=model_generated,
                        # 预报：这一刻只知道"会不会走 Agent"。**事实**在 `done` 里
                        # （那里 `agent_ran` 按轨迹判断，前端应以 `done` 为准）。
                        agent_ran=will_use_agent,
                    )
                ),
                "model": self._chat.name if model_generated else None,
            },
        )

        pieces: list[str] = []
        steps: list[dict[str, Any]] = []
        usage: ModelUsage | None = None

        def capture_usage(reported: ModelUsage) -> None:
            """模型报用量时收下它（流式接口只在最后一帧报，且**可能不报**）。"""
            nonlocal usage
            usage = reported

        # 兼容字段 `model_ms` 是**从进入模型/Agent 段开始的墙钟**：Agent 路径
        # 仍包含多轮模型、工具执行、数据库和收尾校验。真正可比较的模型、
        # 工具、排队与首 token 拆分放在 `resource_usage`；缺数据保持 null。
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
                answer_type=ANSWER_TYPE_DRAFT_GUIDANCE,
                reason_override="建单引导使用确定性流程，不调用模型",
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
                "used_model": result["used_model"],
                "reason": result["reason"],
            }
            return
        elif will_use_agent:
            async for event in self._answer_with_agent(
                prepared,
                question=str(prepared.get("question") or question),
                model_started=model_started,
                run_id=run_id,
            ):
                yield event
            return

        exact_answer = exact_policy_answer(
            str(prepared.get("question") or question), sources
        )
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
                # 固定话术落库；异常原文由 model_error_event 记进日志（2C.5 / #34）
                await self._record_failure(prepared, reason=model_failure_reason(exc))
                yield "error", model_error_event(exc)
                return
        model_ms = int((time.perf_counter() - model_started) * 1000)

        result = await self._finish(
            prepared,
            answer="".join(pieces),
            model_ms=model_ms,
            usage=usage,
            agent_resource_usage=prepared.get("agent_resource_usage"),
            citation_checks=not smalltalk,
            used_model_override=False if exact_answer is not None else None,
            # 闲聊 / 制度直答是调用点就知道的类型；其余按事实分类（2C.6 / #35）
            answer_type=(
                ANSWER_TYPE_SMALLTALK
                if smalltalk
                else ANSWER_TYPE_ANSWER
                if exact_answer is not None
                else None
            ),
            reason_override=(
                "能力说明使用确定性话术，不调用模型" if smalltalk else None
            ),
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
            "resource_usage": result.get("resource_usage"),
        }

    # ------------------------------------------------------------------ 内部

    async def _retrieve_rows(
        self,
        *,
        query_text: str,
        query_embedding: list[float],
        top_k: int,
    ) -> list[tuple[Any, Any, float]]:
        """制度问答与 `search_policy` 共用的检索管道：混合候选 → RRF → 重排。

        两处各写一份会出现「同一句话在工具里与正文里检索结果不同」。词面通道
        过滤零相似度行，避免中文 pg_trgm 失效时零分并列行污染 RRF；
        重排只改顺序，分数口径仍是余弦。
        """
        pool_size = max(top_k, top_k * CANDIDATE_MULTIPLIER)
        if has_lexical_signal(query_text):
            dense_rows, lexical_rows = await self._knowledge.candidates_hybrid(
                query_embedding=query_embedding,
                query_text=normalize_query(query_text),
                top_k=top_k,
                embedding_model=self._embedder.name,
                source_key_prefix=self._source_prefix or None,
                positive_lexical_only=True,
            )
            fused = reciprocal_rank_fusion(
                [
                    [str(chunk.id) for chunk, _doc, _cosine in dense_rows],
                    [str(chunk.id) for chunk, _doc, _cosine in lexical_rows],
                ],
                weights=RRF_WEIGHTS,
            )
            by_id = {
                str(chunk.id): (chunk, doc, cosine)
                for chunk, doc, cosine in [*dense_rows, *lexical_rows]
            }
            pool_ids = [chunk_id for chunk_id, _score in fused[:pool_size]]
            for chunk, doc, cosine in lexical_rows[:top_k]:
                chunk_id = str(chunk.id)
                if chunk_id not in pool_ids:
                    pool_ids.append(chunk_id)
                    by_id.setdefault(chunk_id, (chunk, doc, cosine))
        else:
            dense_rows = [
                (chunk, doc, 1.0 - distance)
                for chunk, doc, distance in await self._knowledge.search_chunks(
                    query_embedding=query_embedding,
                    top_k=pool_size,
                    embedding_model=self._embedder.name,
                    source_key_prefix=self._source_prefix or None,
                )
            ]
            by_id = {str(chunk.id): (chunk, doc, cosine) for chunk, doc, cosine in dense_rows}
            pool_ids = [str(chunk.id) for chunk, _doc, _cosine in dense_rows]
        candidates = [
            RerankCandidate(
                chunk_id=chunk_id,
                content=by_id[chunk_id][0].content,
                doc_title=by_id[chunk_id][1].title,
                chunk_no=by_id[chunk_id][0].chunk_no,
                cosine=by_id[chunk_id][2],
                rank=rank,
            )
            for rank, chunk_id in enumerate(pool_ids[:pool_size], start=1)
        ]
        ordered = rerank(query_text, candidates)
        return [by_id[item.chunk_id] for item in ordered[:top_k]]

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
        focused = focus_question(question)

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
            rows = await self._retrieve_rows(
                query_text=retrieval_question,
                query_embedding=query_embedding,
                top_k=self._top_k,
            )
            sources = [self._to_source(index, row) for index, row in enumerate(rows, start=1)]
        retrieval_ms = int((time.perf_counter() - retrieval_started) * 1000)

        decision = decide_grounding(sources, min_score=self._min_score)
        if decision.use_model:
            # **答前核对条文**（阶段 4.4）：问的是"比例/年限/品牌"这类量化属性，
            # 而检索到的片段里没有它 —— 说明命中的是"同一个话题"，不是"这一条"。
            # 此时调模型只会得到一段编得像真的数字（实测 near_miss 0/5）。
            missing = missing_attributes(focused, [source.content for source in sources])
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
            "question": focused,
            "original_question": question,
            "memory_note": seeded["memory_note"],
            "message_seq": seeded["message_seq"],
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
            "user_prompt": build_user_prompt(focused, sources) if sources else "",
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
                focus_question(question), await self._rewrite_context(session_id=session.id)
            )
            seq = await seed_repo.next_seq(session.id)
            prior = await seed_repo.memory_user_messages(
                session.id, before_seq=seq, limit=50
            )
            memory_note = build_memory_note([record.content or "" for record in prior])
            await seed_repo.append_message(
                session_id=session.id, role="USER", content=question, seq=seq
            )
            await seed_session.commit()
        return {
            "session": session,
            "rewritten": rewritten,
            "message_seq": seq,
            "memory_note": memory_note,
        }

    def _reason(
        self, decision: Any, *, model_generated: bool, agent_ran: bool = False
    ) -> str:
        """给人和日志看的一句话：为什么是这个回答方式。

        四种情况要说得出区别，否则排障时分不清"没检索到"、"阈值太高"、
        "用的是兜底而不是模型"、"走了 Agent 但没用工具" —— 它们的修法完全不同。
        """
        if agent_ran and not model_generated:
            # Agent 跑过、但一个工具都没调（于是退回本地兜底那句确定性话术）。
            # ⚠️ 不特判这一种的话，这里会回 `decision.reason`（"检索结果为空"之类）——
            # 那句话对制度问答是对的，对 Agent 却是**指错方向**：
            # 真正发生的是"模型答不了这个问题、也没去查数据"。
            return "已交给 Agent 处理，但它没有调用任何工具；本次用本地兜底回答"
        if not decision.use_model:
            return decision.reason
        if model_generated:
            return decision.reason
        return f"{decision.reason}；本次用**本地兜底**整理原文，未调用模型"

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
