"""知识问答的 Agent 回答流：执行、弱依据回落与事件结算。

检索准备仍由 `qa.py` 负责；本 mixin 只承接“已经决定走 Agent 之后”的路径，
让问答准备与 Agent 回答两个变更理由分开。
"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

from app.application.agent import AgentStep, run_agent
from app.application.coordinators.auth import Principal
from app.application.coordinators.knowledge._core import KnowledgeOpsCore
from app.application.coordinators.knowledge._shared import (
    _seeded_sources,
    model_error_event,
)
from app.application.ports import ModelUsage
from app.application.tools import agent_used_tools
from app.domain.agent_answer import direct_guard_answer
from app.domain.enums import AgentStopReason
from app.domain.model_resilience import model_failure_reason
from app.domain.prompts import select_prompt
from app.errors import BusinessError


class AgentAnswerOpsMixin(KnowledgeOpsCore):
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
        resource_usage: dict[str, Any] = {}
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
            # 在任何工具步骤开始前就把运行 id 推给前端：
            # 用户中途点「停止」时 `done` 永远不会到，没有这个事件前端拿不到 `run_id`
            # 也就没法「接续跑」（2C.9 / #38）。
            yield "run", {"agent_run_id": str(this_run_id)}
            if run_id is None:
                resume_from = await self._followup_resume_trace(
                    session_id=session.id, question=question
                )
            # 短期记忆：同一会话里最近几轮（见 `_recent_history` 的说明）
            history = await self._recent_history(session_id=session.id)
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
                            # 写工具预检出的待确认提案（没有就是 None）。
                            # 前端靠它渲染"确认创建"按钮 —— 只给摘要文本的话，
                            # 用户找不到确认入口（而那正是这条链的最后一步）。
                            "confirmation": item.confirmation,
                            "model_tool_call_deltas": (
                                item.model_tool_call_deltas or None
                            ),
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
                resource_usage = dict(item.resource_usage)
                agent_sources = list(item.sources)
                prepared["context_version"] = item.context_version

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
        prepared["agent_resource_usage"] = resource_usage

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
                    # 固定话术落库；异常原文由 model_error_event 记进日志（2C.5 / #34）
                    await self._record_failure(prepared, reason=model_failure_reason(exc))
                    yield "error", model_error_event(exc)
                    return
                model_ms = int((time.perf_counter() - model_started) * 1000)
                # ============================ 空回答是**必须拦住**的那种失败 ============================
                # 实测踩到：回落分支第一版没接这段逻辑，两条真制度问题返回了**空正文**。
                # 空回答比"拒答"更糟 —— 页面上一片空白，用户不知道是没查到还是坏了。
                # 所以这里判"一个字都没吐出来"，就换成那句确定性的标准话术。
                # ⚠️ `_finish` 只能调**一次**：第一版先 finish 一次再兜底 finish 一次，
                # 同一提问落了两条 ASSISTANT 消息（第一条还是空正文）。
                final_answer = "".join(pieces)
                final_stop_reason = AgentStopReason.FELL_BACK_TO_POLICY
                if not streamed or not final_answer.strip():
                    final_answer = str(decision.fallback_answer)
                    final_stop_reason = AgentStopReason.FELL_BACK_TO_POLICY_EMPTY
                    yield "delta", {"text": final_answer}
                result = await self._finish(
                    prepared,
                    answer=final_answer,
                    model_ms=model_ms,
                    usage=fallback_usage[-1] if fallback_usage else usage,
                    # ⚠️ 传 False：Agent 一个工具都没调，**这次回答的依据是制度片段**、
                    # 不是 Agent 查到的业务数据。轨迹照旧落库（它是诊断信息）。
                    agent_used=False,
                    agent_steps=steps,
                    agent_stop_reason=final_stop_reason.value,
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
            "resource_usage": result.get("resource_usage"),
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

