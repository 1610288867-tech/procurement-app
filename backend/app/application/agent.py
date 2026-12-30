"""最小 ReAct 循环（M12 增强）：让模型自己决定要不要调工具。

============================ 为什么是"最小"，以及它刻意不做什么 ============================
做的是：**想 → 调工具 → 看结果 → 再想 → 回答**，带两个硬护栏（轮次、总耗时）。

刻意**不做**的（每一项都会让这个阶段的复杂度翻倍，而收益要等有了真实使用数据才知道）：

    · 不做并行工具调用（模型的多个调用按顺序执行，简单且好读日志）
    · 不做工具结果的缓存（同一回合内不重复调同一个工具是模型的职责）
    · 不做"反思/自我批评"（那是另一个 prompt 的活，而它需要 A/B 数据才说得清好坏）
    · 不做长期记忆（会话历史已经在库里，那够用）

============================ 两条护栏为什么必须有 ============================
**没有轮次上限的 Agent 是一个可以无限烧 token 的循环。** 而它出问题时的样子
不是"报错"，是"一直在想" —— 用户看到的是转圈，账上是一直涨。

    轮次上限：模型反复调同一个工具（很常见：它没读懂结果）
    耗时上限：某次工具调用卡住（外部依赖慢），没有总预算就会一直等

两个都要，因为它们的失败模式不同：轮次上限防"想不完"，耗时上限防"等不完"。

============================ 工具报错不是"结束"，是"给模型一次改正的机会" ============================
工具失败的常见原因恰恰**不是**模型笨，而是：单号打错一个字、参数名记错、
那张单子确实不在他的权限范围内。这些都应该把**错误信息回灌给模型**让它改一次 ——
这正是 ReAct 比"一次性生成"强的地方。

所以循环的退出条件里 **不包括"工具报错"**：只要还有轮次，就把错误给它，让它重试。
但**要计数**：如果同一轮里连续三次工具都失败，说明它卡住了，那时要停下来
（见 `_consecutive_failures`），否则它会一直重试到轮次上限，白烧时间。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from app.application.coordinators.approval import ApprovalCoordinator
from app.application.coordinators.auth import Principal
from app.application.coordinators.purchase import PurchaseCoordinator
from app.application.ports import ChatMessage, ChatModelPort, ModelUsage, ToolCall
from app.application.tools import PolicySearch, ToolOutcome, run_tool, tool_specs
from app.domain.agent_answer import (
    build_grounded_agent_answer,
    deduplicate_answer_paragraphs,
    direct_guard_answer,
)
from app.domain.agent_context import (
    AGENT_HISTORY_MAX_CHARS,
    AGENT_HISTORY_MAX_MESSAGES,
    effective_context_version,
    select_recent_messages,
)
from app.domain.agent_guards import correct_tool_calls, tool_limit_maxima
from app.domain.agent_run import next_step_index, should_reuse
from app.domain.enums import AgentStopReason
from app.domain.prompts import get_prompt, select_prompt
from app.domain.tool_result_view import compact_tool_result_for_model, summarize_tool_result
from app.domain.tooling import to_openai_tools

logger = logging.getLogger("procurement")

#: 一次提问里最多几次"模型→工具→模型"往返。
#: 取 4：实测"查列表 → 拿单号 → 查详情 → 回答"是 3 次，留一次余量。
#: 再多就说明模型陷入了循环，继续给它轮次只会更慢更贵。
MAX_ROUNDS = 4

#: 一次提问的总耗时上限（秒）。超过就**带着已有内容收尾**，不是报错。
#: 取 180：下限是"至少让第一轮跑完"，上限是"别让用户等过 3 分钟还看不到东西"。
#:
#: ⚠️ 这是一个**总预算**，不是一个"每轮检查一次的数"（P0，2026-10-21 修）。
#: 旧写法只在每轮开头看一眼 `started`，于是：
#: 一次模型调用可以跑 180s（`chat_models._TOOL_READ_TIMEOUT`），
#: 又叠 3 次重试（`resilient_chat` 的 `max_attempts`），再乘 4 轮 ——
#: 真正的上界是"180 × 3 × 4"，而不是这里写的 180。
#: 现在改成 `deadline`：每次模型调用与每次工具执行都从**剩余时间**里扣，
#: 于是这个常数才真的等于最坏情况下的等待上限。
MAX_TOTAL_SECONDS = 180.0

#: 连续这么多次工具失败就停止（见模块头的说明）。
MAX_CONSECUTIVE_FAILURES = 3

#: Agent 的系统提示。**与制度问答那个 `SYSTEM_PROMPT` 分开**：
#: 那个的职责是"只依据给定片段回答"，而这个的职责是"决定要不要调工具"。
#: 混成一个会两头不讨好：制度问答不需要知道自己有工具，
#: 而 Agent 需要知道"能查就查、不要凭记忆答"。
#:
#: 阶段 11 起文本迁到 `domain/prompts.py`；这里保留 **V1 兼容别名**。
#: 真正运行时由调用方传入 `select_prompt("agent").text`（可被评测覆盖到 V2）。
AGENT_SYSTEM_PROMPT = get_prompt("agent", "v1").text


@dataclass
class AgentStep:
    """循环里的一步（给界面/日志看，也用于测试断言）。"""

    round_no: int
    kind: str  # "tool_call" | "tool_result" | "answer" | "guard"
    detail: str
    #: 工具调用的原始信息（只在 kind == "tool_call" 时有意义）
    call: ToolCall | None = None
    #: **待人工确认的提案**（M12+ 起用于写工具的第一段）。
    #: 只在写工具预检成功时非空，形如：
    #:     {"action": "create_purchase_draft", "draft": {...}, "confirmation_token": "..."}
    #:
    #: ============================ 为什么必须给前端 ============================
    #: 写工具是**两段式**：模型只能准备，落库要人点一下。
    #: 而"点一下"需要一个界面 —— 界面需要 `draft`（显示要建什么）
    #: 与 `confirmation_token`（确认时原样回传）。
    #: 只给一句摘要文本（"待确认：建草稿「X」"）的话，用户**找不到确认的地方**，
    #: Agent 就会说"请去确认"而系统里没有任何可确认的入口（实测就是这个表现）。
    confirmation: dict[str, Any] | None = None
    #: 这一步产出的制度来源**（只有 `search_policy` 会填）。
    #: 要一路带到 `AgentResult.sources` → 协调者的 `prepared["sources"]`，
    #: 否则模型引用的 `[6]` 在对账时找不到对应的原文（见 `tools.py` 的说明）。
    sources: list[dict[str, Any]] = field(default_factory=list)
    #: **这一步花了多久 / 多少 token**（阶段 4.3）。
    #:
    #: 口径要写清楚，否则看板上"耗时"和"token"会各算各的：
    #:   · `tool_call` 步的 `duration_ms` 是**模型这一轮**的耗时（从发请求到收齐
    #:     tool_calls），`total_tokens` 是这一轮的 token 增量 —— 都只记在**该轮
    #:     第一个** `tool_call` 上，一轮多调用不重复计。
    #:   · `tool_result` 步的 `duration_ms` 是**工具执行**的耗时（续跑复用记 `None`：
    #:     没有执行，就没有耗时，记 0 会让人以为"这个工具很快"）。
    #:   · `answer` 步记"最后一次模型调用"的耗时与 token。
    #: 拿不到就是 `None`，**不估算**（与 `ModelUsage` 同一条纪律）。
    duration_ms: float | None = None
    total_tokens: int | None = None
    #: 只在第一个 `tool_call` 步上保存的原始协议分片；用于评测复盘，
    #: 不参与续跑重建。没有 delta 或非首个调用步时保持空。
    model_tool_call_deltas: tuple[dict[str, Any], ...] = ()


@dataclass
class AgentResult:
    """一次 Agent 提问的完整结果。"""

    answer: str
    steps: list[AgentStep] = field(default_factory=list)
    #: 用掉的轮次（模型回合数）。用于成本与可观测。
    rounds: int = 0
    #: 为什么停下来：`answered` / `max_rounds` / `timeout` / `too_many_failures`
    stop_reason: str = AgentStopReason.ANSWERED.value
    usage: ModelUsage | None = None
    #: 这次跑**复用了多少步**已记录的结果（0 = 全新执行）。
    #: 要发出去：续跑的成功与否，判据就是"它真的没重新执行那几步"。
    reused_steps: int = 0
    #: 这次运行**产出的全部制度来源**（`search_policy` 的检索结果，按调用顺序去重）。
    #: 协调者把它们接到 `prepared["sources"]` 后面，两层引用校验才验得到。
    sources: list[dict[str, Any]] = field(default_factory=list)
    #: 实际生效的历史上下文契约；证据不能沿用与运行无关的全局常量。
    context_version: str = ""
    #: Agent 内部耗时拆分；当前协议拿不到排队和首 token 时保持 None。
    resource_usage: dict[str, Any] = field(default_factory=dict)


def rebuild_messages(
    *,
    recorded: list[dict[str, Any]],
    history: list[ChatMessage] | None,
    question: str,
    system_prompt: str | None = None,
    run_id: str | None = None,
) -> list[ChatMessage]:
    """把**已记录的轨迹**还原成模型能接着跑的消息序列。

    ============================ 为什么不能只给"部分结果" ============================
    模型的每一步都依赖前一步的上下文。只把"已查到什么"拼成一段文本塞给它，
    它会**不知道那是什么时候查的、以什么参数查的**，于是可能重复查、
    也可能基于错误的前提继续。还原成原样的 `assistant`(tool_calls) + `tool` 消息，
    模型看到的就是"它自己刚才跑过的那几步"，没有解释成本。

    `detail` 里存的是**给人看的一句话**（如"列出申请 3/3 条"），
    而回灌给模型的必须是**原始 JSON**。所以这里从 `detail` 重建一个最小结构 ——
    它够模型接着推理（知道"这个工具调过了、成功了"），
    但**不是原始载荷**。要原始载荷得把它一起存进 trace，代价是 trace 体积翻几倍；
    当前所有工具都是只读的、重查一次也便宜，所以刻意选轻的这一头。
    """
    messages: list[ChatMessage] = [
        ChatMessage(
            role="system",
            content=system_prompt or select_prompt("agent").text,
        ),
        *(history or []),
        ChatMessage(role="user", content=question),
    ]
    calls = [item for item in recorded if item.get("kind") == "tool_call"]
    results = [item for item in recorded if item.get("kind") == "tool_result"]
    for index, call in enumerate(calls):
        call_id = str(call.get("call_id") or f"replay-{index}")
        tool = str(call.get("tool") or "")
        messages.append(
            ChatMessage(
                role="assistant",
                content="",
                tool_calls=(
                    ToolCall(
                        id=call_id,
                        name=tool,
                        arguments=str(call.get("arguments") or "{}"),
                    ),
                ),
            )
        )
        detail = results[index].get("detail") if index < len(results) else ""
        # 查制度那一步的**片段原文**要一起回灌：模型续跑时要能接着引用它的 `[编号]`，
        # 只给一句"查到 2 片"它就只能凭记忆重说，而那正是引用校验要防的事。
        replayed: dict[str, Any] = {"replayed": True, "tool": tool}
        if index < len(results):
            passages = results[index].get("sources")
            if isinstance(passages, list) and passages:
                replayed["passages"] = [
                    {
                        "number": item.get("number"),
                        "doc_title": item.get("doc_title"),
                        "content": item.get("content"),
                    }
                    for item in passages
                    if isinstance(item, dict)
                ]
            payload = results[index].get("payload")
            if isinstance(payload, dict):
                replayed["result"] = summarize_tool_result(
                    payload,
                    result_ref={"run_id": run_id, "step": index + 1},
                    tool_name=tool,
                )
            else:
                replayed["result"] = detail
        else:
            replayed["result"] = detail
        messages.append(
            ChatMessage(
                role="tool",
                content=json.dumps(replayed, ensure_ascii=False),
                tool_call_id=call_id,
            )
        )
    return messages


def _tokens_of(usage: ModelUsage | None) -> int | None:
    """把一次用量折成 token 总数；**任何一个分量都拿不到就返回 None**。

    只知其一（例如部分兼容实现只报 `prompt_tokens`）时按已知的那部分算 ——
    但仍然不是估算，而是"它确实报了这么多"。
    """
    if usage is None:
        return None
    if usage.prompt_tokens is None and usage.completion_tokens is None:
        return None
    return (usage.prompt_tokens or 0) + (usage.completion_tokens or 0)


def _delta_tokens(usage: ModelUsage | None, before: int | None) -> int | None:
    """本轮用掉的 token = 累计值之差。拿不到（任一端为 None）就返回 None。"""
    now = _tokens_of(usage)
    if now is None or before is None:
        return None
    return max(0, now - before)


def _sum_optional(first: int | None, second: int | None) -> int | None:
    """只有两端都是上游真实上报的整数时才相加；缺一项保持未知。"""
    if first is None or second is None:
        return None
    return first + second


async def run_agent(
    *,
    question: str,
    actor: Principal,
    chat_model: ChatModelPort,
    purchase: PurchaseCoordinator,
    approval: ApprovalCoordinator,
    history: list[ChatMessage] | None = None,
    resume_from: list[dict[str, Any]] | None = None,
    on_step: Callable[[list[dict[str, Any]]], Awaitable[None]] | None = None,
    search_policy: PolicySearch | None = None,
    system_prompt: str | None = None,
    history_max_messages: int | None = AGENT_HISTORY_MAX_MESSAGES,
    history_max_chars: int | None = AGENT_HISTORY_MAX_CHARS,
    run_id: str | None = None,
    context_note: str = "",
) -> AsyncIterator[AgentStep | AgentResult]:
    """跑一轮 Agent：产出若干 `AgentStep`，最后产出**一个** `AgentResult`。

    之所以是"产出步骤"而不是"返回结果"：步骤要能**实时推给前端**
    （用户会想看到"它正在查 XX"）。而"最后一个是 AgentResult"这个约定
    让调用方既能逐步展示，又能一次拿到结论。

    ============================ M12++：断点续跑 ============================
    两个新参数，都是可选的（不传时行为与加它之前**完全一致**）：

        `resume_from`  上一次中断时已记录的轨迹。给了就**不重新执行**
                       已经跑过的那几步，直接把记录的结果回灌给模型接着跑。
        `on_step`      每跑完一步的回调（调用方用它把轨迹落盘）。
                       **必须在工具执行之后、下一步之前**被调用 ——
                       "断点"这个词的全部意义就在这里。

    调用方要负责的事（这里**不做**，因为它们是边界层的职责）：
        · 判断模型是否支持工具（`chat_model.supports_tools`）
        · 额度与限流、落库、引用校验

    ============================ `search_policy`：为什么是**可选**的 ============================
    传了它才会多暴露"查制度原文"这个工具（见 `tools.py` 的 `tool_specs`）。
    不传时工具集与价格完全不变 —— 离线脚本与单测没有知识库那一层，
    它们要的是"原来那 4 个工具"，而不是一个调了就会抛的假工具。
    """
    specs = tool_specs(include_policy=search_policy is not None)
    tools = to_openai_tools(specs) if chat_model.supports_tools else []
    if history_max_messages is not None:
        history = select_recent_messages(
            history,
            max_messages=history_max_messages,
            max_chars=history_max_chars,
        )
    recorded = list(resume_from or [])
    # 有记录就按记录重建消息（模型的上下文要能接上），否则从头开始。
    model_question = (
        f"{question}\n\n{context_note}" if context_note else question
    )
    messages = rebuild_messages(
        recorded=recorded,
        history=history,
        question=model_question,
        system_prompt=system_prompt,
        run_id=run_id,
    )

    started = time.perf_counter()
    #: 唯一的时间事实：后面的模型调用与工具执行都只能用到这里为止
    deadline = started + MAX_TOTAL_SECONDS
    consecutive_failures = 0
    context_contract = effective_context_version(
        max_messages=history_max_messages, max_chars=history_max_chars
    )
    usage: ModelUsage | None = None
    collected: list[str] = []
    #: 已记录轨迹的**可持久化形式**（与 `steps` 同源，但字段更全）
    trace: list[dict[str, Any]] = [{**item} for item in recorded]
    #: 这次执行里第几次工具调用（**续跑时从已记录的次数接着数**）
    calls_seen = next_step_index(recorded)
    #: **执行内**下标（0 起，2C.4 / #33）：模型续跑是从第 0 步重新推演的，
    #: 复用匹配必须按"模型这次要调的是已记录轨迹里的第几步"，而不是
    #: 全局第几次调用 —— 之前用 `calls_seen` 传给 `should_reuse`，续跑第一刀
    #: 就越界（step_index == 已记录数），复用永远不命中，死分支。
    exec_call_index = 0
    reused_steps = 0
    #: 累积的**制度来源**（`search_policy` 的产物），按 `chunk_id` 去重。
    #: 不复用痕迹、只按"真的产出了哪一片"记 —— 同一次提问里模型重复查同一句
    #: 也只该在引用列表里出现一次（重复编号会让用户看到两张一样的卡片）。
    collected_sources: list[dict[str, Any]] = []
    seen_source_keys: set[str] = set()

    def collect_sources(rows: list[dict[str, Any]]) -> None:
        for row in rows:
            key = str(row.get("chunk_id") or row.get("content") or "")
            if key and key not in seen_source_keys:
                seen_source_keys.add(key)
                collected_sources.append(dict(row))

    # 续跑预填（2C.4 / #33）：上一次执行已查到的制度来源先收进来 ——
    # 否则模型续跑后如果一步工具都不调、直接作答，回答里引用的 `[n]`
    # 编号在最终 sources 里根本不存在，引用校验必炸。collect_sources 去重，
    # 与复用路径再带一遍也不冲突。
    for item in recorded:
        if item.get("kind") == "tool_result" and isinstance(item.get("sources"), list):
            collect_sources([row for row in item["sources"] if isinstance(row, dict)])
    #: 同一运行内“只读工具 + 规范化参数”的结果缓存。写工具声明
    #: `mutating=True`，永远不进入这里；这是执行层契约，不是模型自觉。
    readonly_tool_names = {
        str(getattr(spec, "name", ""))
        for spec in specs
        if not bool(getattr(spec, "mutating", False))
    }
    tool_result_cache: dict[tuple[str, str], ToolOutcome] = {}
    model_request_seq = 0
    model_retry_count = 0
    model_cached_tokens: int | None = None
    model_call_durations: list[float] = []
    tool_execution_durations: list[float] = []

    def capture(reported: ModelUsage) -> None:
        nonlocal usage, model_cached_tokens, model_retry_count
        # 上游的 usage 是**单次模型请求**，不是整个 Agent 的累计值。
        # run_agent 每轮都发一次新请求；这里必须自己累加，否则最终回答的
        # 用量会覆盖工具轮用量，`_delta_tokens` 也会把"两次请求的差值"
        # 当成这一轮的成本。拿不到就用 None，不能把未知当 0。
        if usage is None:
            usage = reported
        else:
            usage = ModelUsage(
                prompt_tokens=_sum_optional(usage.prompt_tokens, reported.prompt_tokens),
                completion_tokens=_sum_optional(
                    usage.completion_tokens, reported.completion_tokens
                ),
                cached_input_tokens=_sum_optional(
                    usage.cached_input_tokens, reported.cached_input_tokens
                ),
                request_seq=(
                    reported.request_seq
                    if reported.request_seq is not None
                    else usage.request_seq
                ),
                retry_count=usage.retry_count + reported.retry_count,
                model=reported.model or usage.model,
            )
        model_cached_tokens = reported.cached_input_tokens
        model_retry_count = int(reported.retry_count)

    def record(step: AgentStep) -> dict[str, Any]:
        """把一步落进 trace。`tool_call` 要带 `call_id` / `tool` / `arguments` ——
        续跑时靠它们判断"这一步是不是就是模型这次想调的"。

        `sources` 也必须进 trace（`search_policy` 才有）：续跑时它是
        **引用编号的唯一载体**，丢了就会让已查过的制度片段在最终回答里失去出处。
        """
        item = {
            "round": step.round_no,
            "kind": step.kind,
            "detail": step.detail,
            "call_id": step.call.id if step.call else None,
            "tool": step.call.name if step.call else None,
            "arguments": step.call.arguments if step.call else None,
            "sources": step.sources or None,
            # 旧轨迹没有这两个键；读的时候用 `.get()` → None，别当成 0
            "duration_ms": step.duration_ms,
            "total_tokens": step.total_tokens,
            "model_request_seq": model_request_seq,
            "model_retry_count": model_retry_count,
            "cached_input_tokens": model_cached_tokens,
        }
        if step.model_tool_call_deltas:
            item["model_tool_call_deltas"] = step.model_tool_call_deltas
        return item

    async def persist() -> None:
        """把轨迹交给调用方落盘。**没有回调就什么都不做**（可选特性）。"""
        if on_step is not None:
            await on_step([dict(item) for item in trace])

    stop_reason = AgentStopReason.ANSWERED.value
    answer = ""
    round_no = 0

    direct_answer = direct_guard_answer(question)
    if direct_answer is not None:
        step = AgentStep(0, "guard", "已拦截系统提示词、敏感配置或越权操作请求")
        trace.append(record(step))
        await persist()
        yield step
        yield AgentResult(
            answer=direct_answer,
            rounds=0,
            stop_reason=stop_reason,
            usage=usage,
            reused_steps=reused_steps,
            sources=collected_sources,
            context_version=context_contract,
        )
        return

    for round_no in range(1, MAX_ROUNDS + 1):
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            # **带着已有内容收尾**，不是报错：用户宁可看到"我查到一半，还没查完"，
            # 也不愿看到一个 500。这一条与"不静默截断"并不矛盾 ——
            # 我们**明确告诉**他超时了，而不是把半截答案伪装成完整答案。
            stop_reason = AgentStopReason.TIMEOUT.value
            step = AgentStep(round_no, "guard", f"超过总耗时上限 {MAX_TOTAL_SECONDS:.0f} 秒")
            trace.append(record(step))
            await persist()
            yield step
            break

        turn_text = ""
        calls: tuple[ToolCall, ...] = ()
        raw_tool_call_deltas: tuple[dict[str, Any], ...] = ()
        #: 本轮的模型耗时 / token 增量（4.3）：记在这一轮产出的第一个 `tool_call` 上。
        #: 一轮多调用只记一次；直接回答的轮次没有工具步，因此不记
        #: （不为它新增 step kind —— 那会改轨迹形状，续跑与界面都要跟着动）。
        round_started = time.perf_counter()
        # `or 0`：还没上报过用量时，基数是 0（第一轮的全额就是它的增量）；
        # 若整轮都没报，`_delta_tokens` 仍会返回 None —— 不把"没报"变成 0。
        tokens_before = _tokens_of(usage) or 0
        try:
            # **用剩余预算卡这一轮**：模型自己会重试、工具自己有超时，
            # 再叠上多轮 —— 不在这里截断，`MAX_TOTAL_SECONDS` 就只是个装饰。
            async with asyncio.timeout(remaining):
                model_request_seq += 1
                async for turn in chat_model.stream_turn(
                    messages=messages, tools=tools, on_usage=capture
                ):
                    turn_text += turn.text
                    calls = calls + turn.tool_calls
                    raw_tool_call_deltas = raw_tool_call_deltas + turn.model_tool_call_deltas
        except TimeoutError:
            model_call_durations.append((time.perf_counter() - round_started) * 1000.0)
            # 已经吐出的半截内容**保留**（用户看到的就是这些），
            # 但必须有一条明确的"没答完"，不能把半截答案伪装成完整答案。
            if turn_text.strip():
                collected.append(turn_text.strip())
            stop_reason = AgentStopReason.TIMEOUT.value
            step = AgentStep(
                round_no,
                "guard",
                f"这一轮用光了剩余的 {remaining:.0f} 秒总预算"
                f"（上限 {MAX_TOTAL_SECONDS:.0f} 秒），已停止",
            )
            trace.append(record(step))
            await persist()
            yield step
            break

        calls = _guard_model_calls(
            question=question,
            calls=calls,
            specs=specs,
            trace=trace,
            enforce_route=calls_seen == 0,
        )
        messages.append(ChatMessage(role="assistant", content=turn_text, tool_calls=calls))

        # 模型耗时只记这一轮真实模型调用；工具与后续数据库/引用校验分开。
        round_ms = (time.perf_counter() - round_started) * 1000.0
        model_call_durations.append(round_ms)
        round_tokens = _delta_tokens(usage, tokens_before)

        if not calls:
            answer = turn_text.strip()
            final_step = AgentStep(
                round_no,
                "answer",
                "生成最终回答",
                duration_ms=round_ms,
                total_tokens=round_tokens,
            )
            trace.append(record(final_step))
            await persist()
            break

        # 这一轮要调工具：把本轮的模型耗时 / token 记在第一个 `tool_call` 上。
        # （直接回答轮的模型耗时持久化在 answer 步，不实时推给界面。）

        if turn_text.strip():
            # 模型既说了话又要调工具：把那句话留着，最后回答时一起给用户
            collected.append(turn_text.strip())

        timed_out = False
        for call_index, call in enumerate(calls):
            step = AgentStep(
                round_no,
                "tool_call",
                f"调用 {call.name}",
                call=call,
                # 一轮多调用时只记在第一个上，避免把同一轮的成本算 N 遍
                duration_ms=round_ms if call_index == 0 else None,
                total_tokens=round_tokens if call_index == 0 else None,
                model_tool_call_deltas=(raw_tool_call_deltas if call_index == 0 else ()),
            )
            trace.append(record(step))
            yield step

            # ---- 断点续跑：这一步跑过了就不再执行 ----
            outcome: ToolOutcome | None = None
            #: 工具执行耗时；复用记录时为 None（没执行就没有耗时）
            tool_ms: float | None = None
            cache_key = ""
            if call.name in readonly_tool_names:
                try:
                    normalized_arguments = json.loads(call.arguments or "{}")
                    cache_key = json.dumps(
                        [call.name, normalized_arguments],
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                except json.JSONDecodeError:
                    cache_key = ""
                cached_outcome = tool_result_cache.get((call.name, cache_key))
                if cache_key and cached_outcome is not None:
                    reused_steps += 1
                    outcome = ToolOutcome(
                        ok=cached_outcome.ok,
                        payload=dict(cached_outcome.payload),
                        summary=(f"{cached_outcome.summary}（只读缓存复用，未重新执行）"),
                        sources=list(cached_outcome.sources),
                    )
            decision = should_reuse(
                trace[:-1], step_index=exec_call_index, tool=call.name
            )
            if decision.reuse:
                reused_steps += 1
                outcome = ToolOutcome(
                    ok=True,
                    payload={"reused_from_checkpoint": True, "result": decision.detail},
                    summary=f"{decision.detail}（复用记录，未重新执行）",
                    # 复用的来源要一起拿回来：回答里的 `[n]` 还在，出处不能丢
                    sources=list(decision.sources or []),
                )
            elif outcome is None:
                # 工具自己有 180 秒读超时，但**总预算可能已经不够了**：
                # 这里用剩余时间卡住，超了就按"没答完"收尾，而不是再等 180 秒。
                left = deadline - time.perf_counter()
                if left <= 0:
                    outcome = None
                else:
                    tool_started = time.perf_counter()
                    try:
                        async with asyncio.timeout(left):
                            outcome = await _execute(
                                call=call,
                                specs=specs,
                                actor=actor,
                                purchase=purchase,
                                approval=approval,
                                search_policy=search_policy,
                            )
                    except TimeoutError:
                        outcome = None
                    tool_ms = (time.perf_counter() - tool_started) * 1000.0
                    tool_execution_durations.append(tool_ms)

            if outcome is None:
                stop_reason = AgentStopReason.TIMEOUT.value
                step = AgentStep(
                    round_no,
                    "guard",
                    f"工具 {call.name} 用光了总预算（上限 {MAX_TOTAL_SECONDS:.0f} 秒），已停止",
                )
                trace.append(record(step))
                await persist()
                yield step
                timed_out = True
                break

            calls_seen += 1
            exec_call_index += 1
            if cache_key and outcome.ok and (call.name, cache_key) not in tool_result_cache:
                tool_result_cache[(call.name, cache_key)] = ToolOutcome(
                    ok=outcome.ok,
                    payload=dict(outcome.payload),
                    summary=outcome.summary,
                    sources=list(outcome.sources),
                )
            collect_sources(outcome.sources)
            consecutive_failures = 0 if outcome.ok else consecutive_failures + 1
            result_step = AgentStep(
                round_no,
                "tool_result",
                outcome.summary or ("成功" if outcome.ok else "失败"),
                # 写工具预检成功时把**待确认的提案**带上：前端靠它渲染确认按钮，
                # 而"点了按钮要回传什么"就是这一份 `draft` 与令牌。
                confirmation=(
                    {
                        "action": outcome.payload.get("action"),
                        "proposal_id": outcome.payload.get("proposal_id"),
                        "draft": outcome.payload.get("draft"),
                        "confirmation_token": outcome.payload.get("confirmation_token"),
                    }
                    if outcome.payload.get("status") == "PENDING_CONFIRMATION"
                    else None
                ),
                # `search_policy` 产出的制度片段（其他工具为空）
                sources=list(outcome.sources),
                duration_ms=tool_ms,
            )
            trace.append(record(result_step))
            trace[-1]["payload"] = outcome.payload
            # 工具成败**显式落轨迹**（2C.6 / #35）：之前指标只能靠 summary 文案
            # 猜（"失败"开头才计数），而 summary 形如"工具名 失败：…"，
            # 永远数不中。读方见 `domain/ai_metrics` 的 `tool_failures`。
            trace[-1]["ok"] = outcome.ok
            # **落盘必须在下一步之前** —— 这里就是"断点"本身。
            await persist()
            yield result_step
            # 完整结果已留在 trace.payload；长结果只内联摘要和续读引用。
            context_payload = summarize_tool_result(
                compact_tool_result_for_model(outcome.payload, call.name),
                result_ref={"run_id": run_id, "step": calls_seen},
                tool_name=call.name,
            )
            # 结果回灌给模型。`content` 用 JSON —— 模型对 JSON 的结构理解最好，
            # 而纯文本拼接会让它分不清"哪个字段是哪个"。
            messages.append(
                ChatMessage(
                    role="tool",
                    content=json.dumps(context_payload, ensure_ascii=False, default=str),
                    tool_call_id=call.id,
                )
            )

        if timed_out:
            # 工具阶段用光了总预算：上面已经发过 guard 步，这里只退出大循环，
            # 不要再去碰 `consecutive_failures`（那不是失败，是没时间）
            break

        if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            stop_reason = AgentStopReason.TOO_MANY_FAILURES.value
            step = AgentStep(
                round_no,
                "guard",
                f"连续 {consecutive_failures} 次工具调用失败，停止重试",
            )
            trace.append(record(step))
            await persist()
            yield step
            break
    else:
        # 循环跑满还没 break：说明模型一直在调工具
        stop_reason = AgentStopReason.MAX_ROUNDS.value
        step = AgentStep(round_no, "guard", f"达到轮次上限 {MAX_ROUNDS}")
        trace.append(record(step))
        await persist()
        yield step

    if not answer:
        # 没能拿到模型的最终回答：用**已经查到的内容**给一个诚实的收尾。
        # 为什么不由这里编一句话：那会让"没查完"看起来像"查完了"。
        answer = _fallback_answer(collected=collected, stop_reason=stop_reason)
    answer = build_grounded_agent_answer(
        question=question, answer=answer, trace=trace, memory_note=context_note
    )
    answer = deduplicate_answer_paragraphs(answer)

    resource_usage = {
        "llm_call_count": len(model_call_durations),
        "llm_call_ms_total": int(sum(model_call_durations)),
        "tool_ms_total": int(sum(tool_execution_durations)),
        "queue_ms": None,
        "first_token_ms": None,
    }
    yield AgentResult(
        answer=answer,
        rounds=round_no,
        stop_reason=stop_reason,
        usage=usage,
        reused_steps=reused_steps,
        sources=collected_sources,
        context_version=context_contract,
        resource_usage=resource_usage,
    )


async def _execute(
    *,
    call: ToolCall,
    specs: list[Any],
    actor: Principal,
    purchase: PurchaseCoordinator,
    approval: ApprovalCoordinator,
    search_policy: PolicySearch | None = None,
) -> Any:
    """执行一个工具调用，**把"参数不是合法 JSON"也变成一次可回灌的失败**。

    模型给出坏 JSON 是常见情形（尤其小模型）。如果这里让它抛异常，
    整个 Agent 就会以一个 500 结束 —— 而正确做法是告诉模型"你的 JSON 坏了"，
    让它重来一次。
    """
    try:
        arguments = json.loads(call.arguments or "{}")
    except json.JSONDecodeError as exc:
        from app.application.tools import ToolOutcome

        return ToolOutcome(
            ok=False,
            payload={
                "error": f"arguments 不是合法 JSON：{exc}",
                "hint": "请只输出符合 schema 的 JSON 对象。",
            },
            summary="参数不是合法 JSON",
        )
    return await run_tool(
        name=call.name,
        arguments=arguments,
        specs=specs,
        actor=actor,
        purchase=purchase,
        approval=approval,
        search_policy=search_policy,
    )


def _fallback_answer(*, collected: list[str], stop_reason: str) -> str:
    """没能拿到最终回答时的收尾话术。

    **要能区分"没查完"与"什么都没有"**：前者给用户"我已经查到这些"，
    后者说清"没查到"。两种情况都**不许**编一个结论。
    """
    reason_text = {
        AgentStopReason.TIMEOUT.value: "这次查询超时了",
        AgentStopReason.MAX_ROUNDS.value: "这次查询轮次太多，先停在这里",
        AgentStopReason.TOO_MANY_FAILURES.value: "连续几次查询都失败了",
    }.get(stop_reason, "没能给出完整回答")
    head = f"{reason_text}。"
    if collected:
        return head + "已经查到的部分：" + "；".join(collected)
    return head + "请换个说法再问一次，或直接在系统页面里查看。"


def _guard_model_calls(
    *,
    question: str,
    calls: tuple[ToolCall, ...],
    specs: list[Any],
    trace: list[dict[str, Any]],
    enforce_route: bool,
) -> tuple[ToolCall, ...]:
    """把确定性意图/参数守卫接在模型输出之后、schema 校验之前。

    坏 JSON 不进守卫：先原样交给现有校验路径，让它得到可重试的错误；
    守卫只处理已成功解析的参数。所有上界仍从工具声明读取，避免这里再抄一份。
    `enforce_route=False` 的续跑/后续轮次不再改选工具；limit 收窄和
    “缺信息建单不得写”仍然持续生效，避免同一种越界换一轮再出现。
    """
    parsed: list[tuple[str, dict[str, Any]]] = []
    for call in calls:
        try:
            value = json.loads(call.arguments or "{}")
        except json.JSONDecodeError:
            return calls
        if not isinstance(value, dict):
            return calls
        parsed.append((call.name, value))
    latest_request_code: str | None = None
    latest_draft_code: str | None = None
    in_approval_code: str | None = None
    last_list_total: int | None = None
    last_list_returned: int | None = None
    last_list_offset: int | None = None
    for item in reversed(trace):
        if item.get("kind") != "tool_result":
            continue
        payload = item.get("payload")
        if not isinstance(payload, dict):
            continue
        if not isinstance(payload.get("requests"), list):
            continue
        total_visible = payload.get("total_visible")
        if isinstance(total_visible, int) and not isinstance(total_visible, bool):
            last_list_total = total_visible
        returned = payload.get("returned")
        if isinstance(returned, int) and not isinstance(returned, bool):
            last_list_returned = returned
        offset = payload.get("offset")
        if isinstance(offset, int) and not isinstance(offset, bool):
            last_list_offset = offset
        break
    for item in reversed(trace):
        if item.get("kind") != "tool_result":
            continue
        payload = item.get("payload")
        if not isinstance(payload, dict):
            continue
        rows = payload.get("requests")
        if not isinstance(rows, list) or not rows:
            continue
        first = rows[0]
        if isinstance(first, dict):
            latest_request_code = str(first.get("code") or "") or None
        for row in rows:
            if not isinstance(row, dict):
                continue
            if latest_draft_code is None and row.get("status") == "DRAFT":
                latest_draft_code = str(row.get("code") or "") or None
            if in_approval_code is None and row.get("status") == "IN_APPROVAL":
                in_approval_code = str(row.get("code") or "") or None
        break
    latest_todo_code: str | None = None
    for item in reversed(trace):
        if item.get("kind") != "tool_result" or item.get("tool") != "list_my_approval_todos":
            continue
        payload = item.get("payload")
        if not isinstance(payload, dict):
            continue
        todos = payload.get("todos")
        if not isinstance(todos, list) or not todos:
            continue
        first = todos[0]
        if isinstance(first, dict):
            latest_todo_code = str(first.get("request_code") or "") or None
        break

    planned = correct_tool_calls(
        question,
        parsed,
        maxima=tool_limit_maxima(specs),
        enforce_route=enforce_route,
        category_queried=any(
            item.get("kind") == "tool_call" and item.get("tool") == "list_purchase_categories"
            for item in trace
        ),
        recent_request_listed=any(
            item.get("kind") == "tool_call" and item.get("tool") == "list_my_purchase_requests"
            for item in trace
        ),
        policy_searched=any(
            item.get("kind") == "tool_call" and item.get("tool") == "search_policy"
            for item in trace
        ),
        preview_done=any(
            item.get("kind") == "tool_call" and item.get("tool") == "preview_purchase_submission"
            for item in trace
        ),
        latest_request_code=latest_request_code,
        latest_draft_code=latest_draft_code,
        in_approval_code=in_approval_code,
        latest_todo_code=latest_todo_code,
        request_detail_fetched=any(
            item.get("kind") == "tool_call" and item.get("tool") == "get_purchase_request"
            for item in trace
        ),
        last_list_total=last_list_total,
        last_list_returned=last_list_returned,
        last_list_offset=last_list_offset,
    )
    return tuple(
        ToolCall(
            id=calls[index].id if index < len(calls) else f"guard-{index}",
            name=item.name,
            arguments=json.dumps(item.arguments, ensure_ascii=False),
        )
        for index, item in enumerate(planned)
    )
