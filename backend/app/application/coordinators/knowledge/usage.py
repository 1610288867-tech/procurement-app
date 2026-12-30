"""回答收尾：用量、成本与失败记录（原 knowledge.py 逐字迁入）。"""

from __future__ import annotations

from typing import Any

from app.application.coordinators.knowledge._core import KnowledgeOpsCore
from app.application.coordinators.knowledge._shared import (
    _merge_details,
    logger,
)
from app.application.ports import (
    ModelUsage,
)
from app.application.tools import agent_used_tools
from app.domain.ai_metrics import ANSWER_TYPE_FAILURE, classify_answer_type
from app.domain.citation_support import (
    SupportProblem,
    check_citation_support,
    support_rate,
)
from app.domain.cost import ModelPrice, estimate_cost_micros
from app.domain.grounded_answer import (
    AGENT_IRRELEVANT_PROBLEMS,
    CITATION_WARNING,
    Source,
    check_citation_integrity,
    enforce_no_grounding_refusal,
    normalize_citation_markers,
)
from app.domain.model_pricing import parse_model_prices
from app.domain.structured_reference import check_structured_references


class UsageOpsMixin(KnowledgeOpsCore):
    async def _finish(
        self,
        prepared: dict[str, Any],
        *,
        answer: str,
        model_ms: int = 0,
        usage: ModelUsage | None = None,
        agent_steps: list[dict[str, Any]] | None = None,
        agent_stop_reason: str | None = None,
        agent_run_id: str | None = None,
        reused_steps: int = 0,
        agent_resource_usage: dict[str, Any] | None = None,
        agent_used: bool | None = None,
        used_model_override: bool | None = None,
        citation_checks: bool = True,
        answer_type: str | None = None,
        reason_override: str | None = None,
    ) -> dict[str, Any]:
        """回答的**公共后半段**：两层引用校验 → 追加提示 → 落库。

        ============================ 为什么是**两层**校验 ============================
        | 层 | 函数 | 查什么 | 防的错 |
        | --- | --- | --- | --- |
        | ① 完整性 | `check_citation_integrity` | 引用的**编号**真不真 | 编造出处、通篇无引用 |
        | ② 支撑性 | `check_citation_support` | 引用的**内容**撑不撑得住 | "编号真、内容假"（把 10 万说成 50 万） |

        只做 ① 会放行后者 —— 而后者在 RAG 评测里对应 **Faithfulness（忠实度）**：
        "回答里的事实能不能从被引用的上下文里得到支持"。
        两层都做，才有资格谈"引用可信"。

        校验结果**落库**（`chat_messages`）而不是只写日志：
        计划里定的第一版策略是"**不阻断，但把问题记下来**"，
        记在库里才能积累样本、决定将来是重试还是拒答；
        ② 的 `support_rate` 还是**评测指标的数据来源**（见 `support_rate` 的口径说明）。
        """
        sources: list[Source] = prepared["sources"]
        # 模型偶尔把“本文件编号：M11PAGE-…”整串抄进引用位置；能唯一映射到
        # 某条来源时先归一成 `[n]`，再做引用完整性校验与落库。流式已发出的
        # 原文由前端 `AnswerBody` 用同一规则做显示层归一。
        answer, repaired = normalize_citation_markers(answer, sources)
        if repaired:
            logger.info("引用标记已归一：%s", repaired)
        problems = check_citation_integrity(answer, sources)
        # H-004：第三层只校验“能被片段证伪”的章条指代；不可验证的会被跳过。
        # 与编号完整性共用一个 `citation_problems` 列表（不新增表/字段）。
        problems.extend(
            problem.message for problem in check_structured_references(answer, sources)
        )
        support_problems = check_citation_support(answer, sources)
        rate = support_rate(answer, sources)
        if not citation_checks:
            problems = []
            support_problems = []
            rate = None

        # ============================ Agent 型回答不该套"制度问答"的引用规则 ============================
        # `check_citation_integrity` 的第二条是"有实质内容却没有任何引用编号"——
        # 它对**制度问答**是对的（回答必须能指到原文）。
        # 但 Agent 查的是**业务数据**（"你提过哪些申请"），那种回答**本来就没有制度引用**，
        # 给它套这条规则会得到一个假问题，并在回答末尾贴上一句
        # **误导性**的"请以制度原文为准"（实测：用户会以为系统在让他去翻制度）。
        #
        # 只保留**与来源相关**的那两条：引用了不存在的编号、检索到来源却完全不用。
        #
        # ⚠️ **判据必须是"真的调过工具"，不是"走了 Agent 路径"**（实测踩到，本行改过一次）：
        # 一开始写的是 `bool(agent_steps)`，而 `agent_steps` 在**走 Agent 路径时必然非空**
        # （至少有一条 `answer` 步）—— 于是这个条件**恒为真**。
        # 后果：一个"**没调任何工具**、直接答了制度问题"的回答也被当成数据型回答，
        # 跳过了"有断言必须带引用"这条检查。实测表现是模型回一句半截的
        # "系统里没有查到"，却**没被标出"通篇断言却零引用"** —— 而那正是这条检查存在的意义。
        #
        # 所以只认 `tool_call` / `tool_result`：那才代表"这次回答的依据来自工具调用"。
        # 判据抽成了纯函数（`agent_used_tools`），因为它**必须能离线单测** ——
        # 这个恒真条件在集成测试里凑不出复现场景（需要"检索命中 + 模型一个工具都不调"）。
        #
        # ⚠️ `agent_used` 参数是给**M12++ 的弱依据回落**用的（见 `_answer_with_agent`）：
        # 那时 Agent 一个工具都没调（正常结果），回答改由**制度片段**流式生成 ——
        # 依据不是业务数据，所以这里要能显式说 `False`，而不是靠轨迹去推。
        went_through_tools = (
            agent_used if agent_used is not None else agent_used_tools(agent_steps)
        )
        # 无条件收口是 c766397（阶段 2 答案硬化）的有意设计：工具型回答也收口；
        # 曾叠加的 went_through_tools 条件分支是幂等死代码（该函数幂等），已移除。
        answer = enforce_no_grounding_refusal(answer)
        if went_through_tools or agent_run_id:
            # ============================ 为什么 `agent_run_id` 也算 ============================
            # 实测（7B，2026-10-15）撞到：Agent **确实跑了**（有 run_id）、
            # 回答里给出了真实的单号/金额/状态，但**这一次没有调工具**
            # （它从上下文里拿到了结果）—— 于是 `went_through_tools` 是 False，
            # `check_citation_integrity` 的第 2 条（"有实质内容却没有任何引用编号"）
            # 生效，在**业务数据回答**末尾贴上一句
            # 「来源校验未通过，请以制度原文为准」。
            #
            # 那句话是**误导**：用户问的是"我提过哪些申请"，
            # 而系统在让他去翻制度原文 —— 与他问的事毫无关系。
            #
            # 所以判据改成"**这次回答是不是 Agent 路径产出的**"（有没有 run_id），
            # 而不是"有没有调工具"：走 Agent 就说明它不是在一次制度问答里作断言。
            # 弱依据回落那条路**不会**被误伤 —— 它用 `agent_used=False` 走
            # `_answer_from_policy`，产出的是**基于制度片段**的回答，
            # 那时"必须有引用"这条规则是**对的**，不该抑制。
            problems = [
                item for item in problems if item not in AGENT_IRRELEVANT_PROBLEMS
            ]

        # 提示语只有一个来源（`CITATION_WARNING`）—— 两层问题合并后只追加一次，
        # 避免回答末尾出现两行几乎一样的免责声明（那会让提示贬值成噪音）。
        final = answer + (CITATION_WARNING if (problems or support_problems) else "")
        top_score = max((source.score for source in sources), default=None)
        if agent_resource_usage is None:
            agent_resource_usage = prepared.get("agent_resource_usage")

        session = prepared["session"]
        seq = await self._knowledge.next_seq(session.id)

        # ---- 成本核算：用量与单价都齐了才算得出，缺一个就是"未知"（不是 0）----
        # ⚠️ **Agent 也算"调用了模型"**：它走的是 `stream_turn`（不是 `stream`），
        # 而 `decision.use_model` 对它是 False（检索没依据）。
        # 不把 Agent 的事实传进来，一个花了几秒模型时间的 Agent 回答
        # 在库里会记成"未调用模型" —— 审计字段说谎（实测踩到过）。
        #
        # ⚠️ 但判据是"**真的调过工具**"，不是"走了 Agent 路径"（同一类错漏的第三处）：
        # Agent 一个工具都没调时会退回本地兜底那句写死的话术 —— 那时采用的字**不是模型生成的**，
        # 记成"调用了模型"同样是说谎。`agent_used_tools` 是这条判据的唯一定义处。
        model_generated = (
            used_model_override
            if used_model_override is not None
            else self._model_generated(
                # `bool(agent_steps)` 那一项覆盖**弱依据回落**：那时 Agent 跑过（所以有轨迹）、
                # 一个工具都没调，而回答是**由模型**基于制度片段生成的 ——
                # 模型确实被调用了，`used_model` 就该是 True。
                prepared["decision"],
                agent_used=went_through_tools or bool(agent_steps),
            )
        )
        cost_micros = estimate_cost_micros(
            prompt_tokens=usage.prompt_tokens if usage else None,
            completion_tokens=usage.completion_tokens if usage else None,
            price=self._price_for_model(model_generated),
        )

        # ---- 回答类型（2C.6 / #35 + E6）：显式指定 > 纯函数判据 ----
        # 调用点知道的（闲聊/建单引导/守卫拒答/直答）由调用点传；
        # 其余按事实分类：追问 > 正常 > 拒答（无依据）> 抽取降级（有依据没调模型）。
        if answer_type is None:
            answer_type = classify_answer_type(
                used_model=model_generated,
                decision_use_model=bool(
                    getattr(prepared.get("decision"), "use_model", False)
                ),
                has_support_questions=bool(support_problems),
            )

        message = await self._knowledge.append_message(
            session_id=session.id,
            role="ASSISTANT",
            content=final,
            seq=seq,
            sources=[self._source_payload(source) for source in sources],
            citation_problems=problems or None,
            prompt_version=prepared.get("prompt_version"),
            support_details=_merge_details(
                [self._support_payload(problem) for problem in support_problems],
                agent_steps=agent_steps,
                agent_stop_reason=agent_stop_reason,
                # ⚠️ **必须传**：第一版给 `_merge_details` 加了参数却漏了这一处，
                # 于是落库的 `run_id` 一直是 `null` —— 而**抑制误导提示的判据
                # 用的正是它**（见下面 `went_through_tools or agent_run_id`）。
                # 症状是"代码看着改对了、行为没变"，属于签名与调用点不同步的典型形态。
                agent_run_id=agent_run_id,
            ),
            support_rate=rate,
            top_score=top_score,
            retrieval_ms=prepared.get("retrieval_ms"),
            model_ms=model_ms,
            prompt_tokens=usage.prompt_tokens if usage else None,
            completion_tokens=usage.completion_tokens if usage else None,
            estimated_cost_micros=cost_micros,
            used_model=model_generated,
            answer_type=answer_type,
        )
        await self._uow.commit()
        return {
            "message_id": str(message.id),
            "session_id": str(session.id),
            "answer": final,
            "sources": [self._source_payload(source) for source in sources],
            "citation_problems": problems,
            "support_problems": [self._support_payload(p) for p in support_problems],
            # `None` = 这次回答不适用该指标（没有引用句），与 `0.0`（全不可信）不同 ——
            # 评测汇总时必须分开，否则均值会被"不适用"系统性压低。
            "support_rate": rate,
            # ---- 可观测：延迟与成本（`None` = 未知，不是 0）----
            "retrieval_ms": prepared.get("retrieval_ms"),
            "model_ms": model_ms,
            "prompt_tokens": usage.prompt_tokens if usage else None,
            "completion_tokens": usage.completion_tokens if usage else None,
            "estimated_cost_micros": cost_micros,
            "used_model": model_generated,
            "answer_type": answer_type,
            "reason": (
                reason_override
                if reason_override is not None
                else self._reason(
                    prepared["decision"],
                    model_generated=model_generated,
                    # "走过 Agent 路径"这件事由轨迹本身表达（有轨迹 ⇒ Agent 跑过）——
                    # 用它区分"制度问答没依据"与"Agent 答不了又没查数据"，否则前者的话术会指错方向
                    agent_ran=bool(agent_steps),
                )
            ),
            "top_score": top_score,
            # ---- Agent 轨迹（只在走 Agent 时有值）----
            # 非流式那条路也要把它们给出来：`stop_reason` 是"这次为什么停了"的
            # 唯一线索（超时？轮次用完？工具一直失败？），
            # 而这三种情况的用户体感都是"没答好"，不给原因就没法归因。
            "agent_steps": agent_steps or None,
            "agent_stop_reason": agent_stop_reason,
            #: 这次运行的 id 与复用步数（M12++）。**必须回给客户端** ——
            #: 没有 `agent_run_id`，"续跑"这件事在接口上就不存在
            #: （客户端不知道该拿什么 id 回来）。
            "agent_run_id": agent_run_id,
            "agent_reused_steps": reused_steps,
            "resource_usage": agent_resource_usage
            or {
                "llm_call_count": 0,
                "llm_call_ms_total": 0,
                "tool_ms_total": 0,
                "queue_ms": None,
                "first_token_ms": None,
            },
        }

    def _price_for_model(self, model_generated: bool) -> ModelPrice | None:
        """这次调用该用哪条单价。

        ============================ 三种情况，必须分开 ============================
        · **本地兜底**（没调模型）→ 不产生费用。这里返回 `None`，
          但注意 `estimate_cost_micros` 也会因为**没有用量**而返回 `None` ——
          两个 `None` 叠加仍是"未知"，语义上正确（"没调用"本来就没有成本可言）；
        · **模型，价格表里有它** → 用它算（本机 llama.cpp 一样按模型名查 ——
          没配单价时落"未知"，这比"当成 0 成本"诚实）；
        · **模型，价格表里没有** → `None`（未知）。**不拿别的模型的价去套** ——
          那会让成本报表看起来完整，实际上是编的。
        """
        if not model_generated:
            return None
        prices, problems = parse_model_prices(self._price_config)
        if problems:
            # 坏配置**不静默**：一条写错的价格会让该模型全部记成"成本未知"，
            # 而"为什么未知"必须能从日志里看出来。
            logger.warning("模型价格表有 %d 条无法解析：%s", len(problems), problems[:3])
        return prices.get(self._chat.name)

    @staticmethod
    def _support_payload(problem: SupportProblem) -> dict[str, Any]:
        """一条支撑性问题的对外形状（落库与响应共用，**不手拼两份**）。"""
        return {
            "kind": problem.kind,
            "detail": problem.detail,
            "sentence_index": problem.sentence_index,
        }

    async def _record_failure(self, prepared: dict[str, Any], *, reason: str) -> None:
        """模型失败时也把这件事落库（用户看到的是 error 事件）。

        不写这条的话，库里只有"用户问了"没有"回答失败了" ——
        事后统计"多少问题没答出来"会漏掉最需要看的那一类。
        """
        session = prepared["session"]
        seq = await self._knowledge.next_seq(session.id)
        await self._knowledge.append_message(
            session_id=session.id,
            role="ASSISTANT",
            content=f"（回答失败：{reason}）",
            seq=seq,
            sources=[self._source_payload(source) for source in prepared["sources"]],
            citation_problems=[reason],
            used_model=self._model_generated(prepared["decision"]),
            prompt_version=prepared.get("prompt_version"),
            # 失败是显式类型：不再靠 content 前缀反推（2C.6 / #35）
            answer_type=ANSWER_TYPE_FAILURE,
        )
        await self._uow.commit()
