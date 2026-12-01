"""知识库与问答的用例（M11）。

============================ 这个协调者负责的六件事 ============================
1. **上传制度文档**（管理员）：落原文 → 归一化 → 切分 → 算向量 → 存片段；
2. **看切分结果**（管理员）：出问题时一眼看出是"没检索到"还是"切碎了"；
3. **提问**（登录用户）：向量检索 → 阈值判定 → （可选）调模型 → 引用校验 → 存消息；
4. **会话历史**（只列自己的）；
5. **SSE 事件流**：`meta` → `delta` → `done` / `error`。

============================ 顺序不能反：先检索，再决定要不要问模型 ============================
计划里说得很直白："很多人一上手就『接个大模型』，结果做出一个会编造制度条文的玩具。
**正确顺序是：先有知识库，再有检索，最后才是模型。**"

落到代码里就是这一行判断的位置：

    decision = decide_grounding(sources, min_score=...)
    if not decision.use_model:
        # 检索为空或全部低于阈值：**不调用模型**，直接返回"未找到相关规定"
        ...

**它必须在构造 Prompt 之前、在拿到模型客户端之前**。写成"先问模型、
拿到回答再检查有没有依据"就等于没有这道闸门 —— 模型已经答完了。

============================ 引用校验：发现问题不阻断，但要说出来 ============================
计划定的第一版策略：**不阻断**，把问题记进 `chat_messages.citation_problems`
并在回答末尾追加一行提示。理由：直接拒答会让用户觉得"明明答得挺好却用不了"，
而这类问题需要样本量才能决定是"重试一次"还是"换成拒答"。
**关键是这个校验必须存在** —— 它今天的价值是让问题可见。

============================ 为什么问答不写 `request_events` ============================
`request_events` 是**单据的时间线**（只追加、永不修改，是审计证据）。
问答不是单据事件，它有自己的一张表（`chat_messages`）。
把两者混在一起会让"这张单子经历过什么"这条查询里出现一堆聊天记录 ——
而且会破坏"事件流只记单据状态变化"这个语义。
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import IntegrityError

if TYPE_CHECKING:  # 只在类型检查时导入：运行时不希望 application 依赖 SQLAlchemy 的具体类型
    from sqlalchemy.ext.asyncio import AsyncSession

from app.application.agent import AgentStep, run_agent
from app.application.coordinators.approval import ApprovalCoordinator
from app.application.coordinators.audit import AuditTrail
from app.application.coordinators.auth import Principal
from app.application.coordinators.purchase import PurchaseCoordinator
from app.application.ports import (
    ChatMessage,
    ChatModelPort,
    EmbeddingPort,
    ModelUsage,
    ObjectStorePort,
    UnitOfWork,
)
from app.application.tools import agent_used_tools
from app.domain.agent_run import RESUMABLE_STATUSES, RUN_FINISHED
from app.domain.chunking import chunk_text, normalize_text
from app.domain.citation_support import (
    SupportProblem,
    check_citation_support,
    support_rate,
)
from app.domain.cost import ModelPrice, estimate_cost_micros
from app.domain.embedding import VECTOR_DIM
from app.domain.grounded_answer import (
    AGENT_IRRELEVANT_PROBLEMS,
    CITATION_WARNING,
    NO_GROUNDING_ANSWER,
    GroundingDecision,
    Source,
    build_user_prompt,
    check_citation_integrity,
    decide_grounding,
    has_confident_grounding,
    normalize_citation_markers,
)
from app.domain.model_pricing import parse_model_prices
from app.domain.model_resilience import CircuitOpenError
from app.domain.policy_support import NO_ATTRIBUTE_REASON, missing_attributes
from app.domain.prompts import select_prompt
from app.domain.query_rewrite import (
    ConversationContext,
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
from app.domain.structured_reference import check_structured_references
from app.errors import BusinessError, ConflictError, NotFoundError
from app.infrastructure.chat_models import LocalExtractiveChat
from app.infrastructure.records.knowledge import DOC_FAILED, DOC_PENDING
from app.infrastructure.repositories.knowledge_repo import KnowledgeRepository

#: 与 `app/main.py` 用同一个 logger 名（`procurement`）——
#: 这样日志的格式、级别与输出目标由**一处**决定，不在这里另起一套。
logger = logging.getLogger("procurement")

SMALLTALK_ANSWER = (
    "我可以帮你查询采购制度、查看采购申请与审批待办，并准备采购草稿；"
    "真正建单前需要你在前端确认。"
)


def model_error_event(exc: BaseException) -> dict[str, Any]:
    """把"模型调用失败"翻译成前端能据此**决定要不要重试**的结构。

    ============================ 为什么流式不能只发一句话 ============================
    流式的 error 事件是前端唯一的信号源。原先只发 `{"message": "模型调用失败：…"}`，
    于是"熔断打开"与"网络抖一下"在界面上长得一模一样 —— 前端只能盲重试，
    而熔断期间重试恰好是最坏的动作（AWS 那篇断路器实践的原话：
    调用方把 `CIRCUIT_OPEN` 当瞬时错误重试，是熔断打不灭的主要原因）。

    所以这里按"能不能重试"分两档：
    - 熔断打开：`CIRCUIT_OPEN` + `retryable: false` + 剩余秒数 + 一句"别换问法再试"；
    - 其它失败：`MODEL_CALL_FAILED` + `retryable: true`（网络抖动确实值得再试一次）。

    与 `app/main.py` 的 `circuit_open_handler` 字段保持一致 —— 同一种情况，
    流式与非流式不能给前端两套口径。
    """
    if isinstance(exc, CircuitOpenError):
        return {
            "code": "CIRCUIT_OPEN",
            "message": str(exc),
            "retryable": False,
            "retry_after_seconds": round(exc.retry_after_seconds, 1),
            "hint": "上游模型连续失败，已暂时停止调用。请不要立即重试，也不要换一种问法再试；稍后再来。",
        }
    return {
        "code": "MODEL_CALL_FAILED",
        "message": f"模型调用失败：{exc}",
        "retryable": True,
    }


def _merge_details(
    support_details: list[dict[str, Any]],
    *,
    agent_steps: list[dict[str, Any]] | None,
    agent_stop_reason: str | None,
    agent_run_id: str | None = None,
) -> list[dict[str, Any]] | None:
    """把"引用支撑性问题"与"Agent 执行轨迹"合并进同一个 JSONB 列。

    ============================ 为什么合进 `support_details` 而不加新列 ============================
    Agent 轨迹是**诊断信息**，它不是"回答质量"的一部分，查询方式也还不确定。
    为一个用途未定的东西加一列（还要一条迁移）不划算 ——
    而 `support_details` 本来就是"这次回答的一些结构化问题与说明"，语义上放得下。

    代价说清楚：`support_details` 因此**不再只装 `SupportProblem`**，
    读它的人要知道里面可能有一个 `kind == "agent"` 的条目。
    所以这里**显式用 `kind` 区分**，而不是靠位置或额外字段。

    `agent_steps` 为空时不写任何东西（**不加一个空壳条目**：
    那会让"这次是 Agent 回答"与"这次不是"看起来一样）。
    """
    merged = list(support_details)
    if agent_steps:
        merged.append(
            {
                "kind": "agent",
                "detail": f"Agent 执行 {len(agent_steps)} 步，停止原因 {agent_stop_reason}",
                "sentence_index": None,
                "steps": agent_steps,
                "stop_reason": agent_stop_reason,
                #: 这次运行的 id（M12++）。有了它，这条回答就能追溯到
                #: `agent_runs` 里那次运行 —— 中断过、续跑过都查得到。
                "run_id": agent_run_id,
            }
        )
    return merged or None

#: 允许的制度文档类型。**刻意只有两种**：
#: PDF 抽文本要额外的库（`pypdf` 之类），而那属于"要不要为 M11 再加一个依赖"的决定 ——
#: 第一版先用最稳的两类（纯文本 / Markdown），把链路跑通。
#: 需要 PDF 时再加解析器，而不是现在装一个用不上的库。
ALLOWED_CONTENT_TYPES = {
    "text/plain": ".txt",
    "text/markdown": ".md",
}

#: 类型缺失时**按扩展名补全**（与 M9 附件那条规则同一个思路，但这里更窄：
#: 只认这两个扩展名，不做通用 MIME 猜测）。
#:
#: 为什么必须有这一步：`httpx` 与一些客户端在发送 `text/plain` 的 multipart 部分时
#: **不带 `Content-Type`**，于是 Starlette 给的是 `None`。实测就是这样 ——
#: 结果所有 `.txt` 制度都被 422 挡掉（"只收纯文本与 Markdown（收到 application/octet-stream）"），
#: 而 curl 与浏览器的行为还不完全一样，属于"换个人试就复现不了"的那类问题。
#:
#: ⚠️ 这里**只补声明类型，不代替内容校验** —— 与 M9 的纪律一致：
#: 扩展名永远只是"补全声明"，不能用来判断文件内容安不安全。
#: 制度文档不执行、不渲染，所以第一版不做魔数校验；真要收 PDF 时必须补上。
EXTENSION_CONTENT_TYPES = {
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
}
#: 单份制度的文本上限（字符）。比附件上限（10 MB）小得多 ——
#: 因为这里要**全量切分并逐片算向量**，一份几十万字的文档会让上传请求卡很久。
MAX_DOC_CHARS = 200_000
#: 会话标题取问题的前 N 个字符。
TITLE_LENGTH = 60


def _infer_content_type(filename: str | None) -> str | None:
    """按扩展名补全声明类型。认不出返回 `None`。

    ⚠️ **不要兜底成 `application/octet-stream`**：那样调用处就分不清
    "补全成功"与"压根没认出来"，而这两种情况要给用户完全不同的提示
    （一个是"能收"，一个是"只收 txt / md"）。
    """
    if not filename:
        return None
    lowered = filename.lower()
    for suffix, content_type in EXTENSION_CONTENT_TYPES.items():
        if lowered.endswith(suffix):
            return content_type
    return None


class KnowledgeCoordinator:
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
            # ⚠️ 这里**不能 yield**（生成器正在关闭），只能用同步的收尾路径；
            # 而 `commit` 是异步的 —— 所以退回"不写状态"，
            # 让 `sweep_stale_running` 在下次请求时把它判成 INTERRUPTED。
            # 少一次精确标记，换来的是不会在关闭过程中抛二次异常。
            logger.info("Agent 运行 %s 的客户端断开，留给 sweep 判定中断", run.id)
            raise
        except BaseException as exc:  # noqa: BLE001 - 要如实归类后重新抛出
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
        rows = await self._knowledge.list_messages(session_id)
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

    async def _recent_history(self, *, session_id: uuid.UUID, limit: int = 6) -> list[ChatMessage]:
        """取同一会话里最近几条消息，当作**短期记忆**喂给 Agent。

        ⚠️ 这是本次改动**顺手补上的一个真缺口**：`run_agent` 的 `history`
        参数一直存在、却**从来没人传过** —— 于是 Agent 连"那第 2 张单子呢"
        这种追问都接不上（而 `chat_messages` 表与 `list_messages` 本来就有）。

        `limit` 数的是**消息条数**（一问一答算两条），除 2 才是"几轮对话"。
        取 6 = 最近 3 轮：再多会让上下文变长，而 Agent 的轮次上限本来就只有 4 ——
        把 token 花在更早的对话上不划算。

        工具调用与结果**不在这里**（它们在 `agent_runs.trace`），
        所以重建不出完整的工具上下文；但"上一句问了什么、答了什么"
        已经足够让追问接上，也不会误导模型以为工具结果还在。
        """
        rows = await self._knowledge.list_messages(session_id)
        history: list[ChatMessage] = []
        for record in rows[-limit:]:
            role = "assistant" if record.role == "ASSISTANT" else "user"
            content = (record.content or "").strip()
            if content:
                history.append(ChatMessage(role=role, content=content))
        # 最后一条是**这次刚追加进去的问题**（`_prepare` 里写的）——
        # 它会由 `run_agent` 自己再作为 `user` 消息加一次，留着就重复了。
        # 重复的问题会让模型以为用户问了两遍。
        if history and history[-1].role == "user":
            history.pop()
        return history

    def __init__(
        self,
        *,
        knowledge: KnowledgeRepository,
        object_store: ObjectStorePort,
        chat_model: ChatModelPort,
        embedder: EmbeddingPort,
        uow: UnitOfWork,
        top_k: int,
        min_score: float,
        strong_score: float = 0.70,
        source_prefix: str = "",
        price_config: str = "",
        purchase: PurchaseCoordinator | None = None,
        approval: ApprovalCoordinator | None = None,
        session: AsyncSession | None = None,
        audit: AuditTrail | None = None,
    ) -> None:
        self._knowledge = knowledge
        self._store = object_store
        self._chat = chat_model
        #: 算向量的实现（本地哈希 / 真模型）。**由边界层按配置选**，这里不做判断 ——
        #: 与 `chat_model` 同一个理由：测试要注入一个"故意给错维度"的实现来验证校验，
        #: 而"选哪个实现"写死在协调者里，那条验证就只能靠真模型碰运气。
        self._embedder = embedder
        self._uow = uow
        self._top_k = top_k
        self._min_score = min_score
        #: "依据够不够硬"的第二道线（见 `_should_use_agent` 的三档判据）
        self._strong_score = strong_score
        #: 检索范围限制（来源键前缀）。**生产留空**；只有质量门禁会把它设成 `EVAL-`。
        #: 为什么需要它：门禁的分母（语料池）必须固定，否则"多灌几份制度"会被
        #: 读成"检索变差了"—— 实测踩到过 MRR 0.932 → 0.848，代码一个字没改。
        #: 见 `Settings.knowledge_source_prefix`。
        self._source_prefix = source_prefix.strip()
        #: 模型价格表配置（`model=输入价,输出价;...`），用于成本核算。
        #: **保留原始字符串**而不是解析后的字典：坏配置要在**每次真正用到时**
        #: 报一次警告（而不是启动时静默丢掉），而且改了 .env 重启即生效。
        self._price_config = price_config
        #: Agent 工具要用的两个协调者。**默认 `None` = 关掉 Agent 路径**：
        #: 没有它们时行为与加 Agent 之前**完全一致**（直接回"制度中没有找到相关规定"）。
        #: 这个默认值让"加了 Agent"这件事可以被逐层接上，而不是一次性改完所有装配点。
        self._purchase = purchase
        self._approval = approval
        #: 知识库文档审计（批次 A3 / H-002）：只有管理员写入口会注入。
        #: 上传/重试写“**受理成功**”审计（与建行 / 认领同一事务）；
        #: 停用/恢复写（它们改变“哪些制度参与检索”）。
        self._audit = audit
        #: Agent 运行记录（M12++）。**用请求那个会话** —— `agent_runs.session_id`
        #: 外键指向 `chat_sessions`，而那个会话行是 `_prepare` 在同一次请求里
        #: 刚建、还没提交的；独立会话看不到它，插入会直接外键违约（实测撞到过，
        #: 见 `_agent_run` 的说明）。
        #:
        #: ⚠️ **`session` 现在必填**（原来是 `session or SessionFactory()`）：
        #: 那个回退是为了"离线脚本没有请求会话"这一种情况，代价是**用例层
        #: 直接 import 了会话工厂**（RISKS 第一节第 1 条）。现在改成缺了就直接报错 ——
        #: 装配点只有 `build_knowledge_coordinator` 一处，它一直都会传。
        #: 宁可启动就炸，也不要留一条"悄悄自己开会话"的暗路：
        #: 那条路与外键（`agent_runs.session_id`）的要求本身就冲突，实测撞过。
        if session is None:
            raise RuntimeError(
                "KnowledgeCoordinator 需要请求会话（`session`）—— "
                "请走 build_knowledge_coordinator 装配，不要绕过它"
            )
        from app.infrastructure.repositories.agent_run_repo import AgentRunRepository

        self._run_repo = AgentRunRepository(session)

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

    # ------------------------------------------------------------------ 会话

    async def list_sessions(self, *, user_id: uuid.UUID) -> list[dict[str, Any]]:
        sessions = await self._knowledge.list_sessions(user_id=user_id)
        return [
            {
                "id": str(session.id),
                "title": session.title,
                "created_at": session.created_at.isoformat(),
            }
            for session in sessions
        ]

    async def session_messages(
        self, *, user_id: uuid.UUID, session_id: uuid.UUID
    ) -> list[dict[str, Any]]:
        session = await self._knowledge.get_session(session_id)
        if session is None or session.user_id != user_id:
            # 别人的会话一律 404（不告诉它存在）—— 与全项目的可见范围口径一致
            raise NotFoundError(f"会话不存在：{session_id}")
        messages = await self._knowledge.list_messages(session_id)
        return [
            {
                "id": str(message.id),
                "role": message.role,
                "content": message.content,
                "seq": message.seq,
                "sources": message.sources,
                "citation_problems": message.citation_problems,
                "used_model": message.used_model,
                "top_score": message.top_score,
                "created_at": message.created_at.isoformat(),
            }
            for message in messages
        ]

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
            )

        if not prepared["decision"].use_model:
            answer = prepared["decision"].fallback_answer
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
        if smalltalk:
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
        will_use_agent = False if smalltalk else self._should_use_agent(prepared)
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
        elif will_use_agent:
            async for event in self._answer_with_agent(
                prepared,
                question=question,
                model_started=model_started,
                run_id=run_id,
            ):
                yield event
            return

        if not decision.use_model:
            # **不调用模型**：直接给那句固定回答。文字不进模型、不进网络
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
        session = await self._ensure_session(
            user_id=user_id, session_id=session_id, question=question
        )
        # **先取上下文，再写当前问题**：改写要的是“上一轮”，不是这一轮。
        rewritten = rewrite_retrieval_query(
            question, await self._rewrite_context(session_id=session.id)
        )
        retrieval_question = rewritten.query
        if rewritten.used_context:
            logger.info(
                "检索 query 已按上一轮改写 reason=%s query=%s",
                rewritten.reason,
                retrieval_question,
            )

        seq = await self._knowledge.next_seq(session.id)
        await self._knowledge.append_message(
            session_id=session.id, role="USER", content=question, seq=seq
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

    async def _ensure_session(
        self, *, user_id: uuid.UUID, session_id: uuid.UUID | None, question: str
    ) -> Any:
        """拿到会话；没给就新建一个，标题取问题的前若干字。

        会话**归属校验**在这里：给了别人的 session_id 一律 404，
        不能把问题追加到别人的会话里（那既是越权、也会把两个人的对话混在一起）。
        """
        if session_id is None:
            return await self._knowledge.create_session(
                user_id=user_id, title=question[:TITLE_LENGTH]
            )
        session = await self._knowledge.get_session(session_id)
        if session is None or session.user_id != user_id:
            raise NotFoundError(f"会话不存在：{session_id}")
        return session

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
            rows = await self._knowledge.search_chunks(
                query_embedding=embedding,
                top_k=wanted,
                # 与 `_prepare` 同一个过滤：只查当前模型算的向量
                embedding_model=self._embedder.name,
                source_key_prefix=self._source_prefix or None,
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
        stop_reason = "answered"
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
        if not agent_used_tools(steps):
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
                    agent_stop_reason="fell_back_to_policy",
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
                        agent_stop_reason="fell_back_to_policy_empty",
                        agent_run_id=str(actual_run_id) if actual_run_id else None,
                    )
                yield "done", self._done_payload(
                    result,
                    rounds=rounds,
                    stop_reason="fell_back_to_policy",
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
            ):
                if isinstance(item, AgentStep):
                    steps.append(
                        {
                            "round": item.round_no,
                            "kind": item.kind,
                            "detail": item.detail,
                            "tool": item.call.name if item.call else None,
                            # 与流式那条路同一个字段（见 `_answer_with_agent`）：
                            # 两条路的 `step` 形状必须一致，否则前端要写两套解析。
                            "confirmation": item.confirmation,
                        }
                    )
                    continue
                pieces.append(item.answer)
                usage = item.usage
                stop_reason = item.stop_reason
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
        if (
            not agent_used_tools(steps)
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
        agent_used: bool | None = None,
        used_model_override: bool | None = None,
        citation_checks: bool = True,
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
        used_remote = (
            used_model_override
            if used_model_override is not None
            else self._used_remote(
                # `bool(agent_steps)` 那一项覆盖**弱依据回落**：那时 Agent 跑过（所以有轨迹）、
                # 一个工具都没调，而回答是**由模型**基于制度片段生成的 ——
                # 远端模型确实被调用了，`used_model` 就该是 True。
                prepared["decision"],
                agent_used=went_through_tools or bool(agent_steps),
            )
        )
        cost_micros = estimate_cost_micros(
            prompt_tokens=usage.prompt_tokens if usage else None,
            completion_tokens=usage.completion_tokens if usage else None,
            price=self._price_for_remote(used_remote),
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
            used_model=used_remote,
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
            "used_model": used_remote,
            "reason": self._reason(
                prepared["decision"],
                used_remote=used_remote,
                # "走过 Agent 路径"这件事由轨迹本身表达（有轨迹 ⇒ Agent 跑过）——
                # 用它区分"制度问答没依据"与"Agent 答不了又没查数据"，否则前者的话术会指错方向
                agent_ran=bool(agent_steps),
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
        }

    def _price_for_remote(self, used_remote: bool) -> ModelPrice | None:
        """这次调用该用哪条单价。

        ============================ 三种情况，必须分开 ============================
        · **本地兜底**（没调模型）→ 不产生费用。这里返回 `None`，
          但注意 `estimate_cost_micros` 也会因为**没有用量**而返回 `None` ——
          两个 `None` 叠加仍是"未知"，语义上正确（"没调用"本来就没有成本可言）；
        · **远端模型，价格表里有它** → 用它算；
        · **远端模型，价格表里没有** → `None`（未知）。**不拿别的模型的价去套** ——
          那会让成本报表看起来完整，实际上是编的。
        """
        if not used_remote:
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
            used_model=self._used_remote(prepared["decision"]),
            prompt_version=prepared.get("prompt_version"),
        )
        await self._uow.commit()


def _doc_snapshot(doc: Any) -> dict[str, Any]:
    """审计用白名单：只记“哪一版、什么状态、用不用、为什么失败”，不记全文。

    `failure_reason` 是 H-002 加的：重试成功后 `mark_ready` / `claim_failed_doc`
    会把它清空，不留在审计里就等于“失败原因永久丢失”。它是异常消息（最多 500 字），
    不含制度正文，也不含用户提供的文件名。
    """
    return {
        "id": str(doc.id),
        "source_key": doc.source_key,
        "title": doc.title,
        "version": int(doc.version),
        "status": doc.status,
        "active": bool(doc.active),
        "effective_from": doc.effective_from.isoformat(),
        "embedding_model": doc.embedding_model,
        "failure_reason": doc.failure_reason,
    }


def _reference_facts(
    sources: Any, doc_id: uuid.UUID
) -> tuple[list[int], list[str]]:
    """从回答快照里安全提取精确文档的版本与片段定位。

    `sources` 是历史 JSONB，可能来自旧代码或异常测试数据。任何非对象、缺字段、
    错类型都跳过，不能因为一条坏快照让整个反查接口 500。
    """
    versions: set[int] = set()
    chunk_ids: list[str] = []
    if not isinstance(sources, list):
        return [], []
    expected = str(doc_id)
    for source in sources:
        if not isinstance(source, dict):
            continue
        if str(source.get("doc_id") or "") != expected:
            continue
        version = source.get("doc_version")
        if isinstance(version, int) and not isinstance(version, bool):
            versions.add(version)
        chunk_id = source.get("chunk_id")
        if isinstance(chunk_id, str) and chunk_id and chunk_id not in chunk_ids:
            chunk_ids.append(chunk_id)
    return sorted(versions), chunk_ids


def _seeded_sources(checkpoint: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """从续跑记录里捞出**已经分配过引用编号**的制度片段（保持原顺序、按 `chunk_id` 去重）。

    只认 `tool_result` 步上的 `sources` —— 那是 `search_policy` 真正产出过的东西
    （`application/agent.py` 的 `record()` 负责把它写进 trace）。

    **为什么续跑必须靠它**：编号是"第几片"，而不是"第几次查"。续跑时若从 0 重新数，
    这次新查到的片段会拿到上次已经用过的编号 → 模型在回答里写的 `[6]`
    指到了另一片原文，而引用校验只会检查"6 存在" → **通过**。
    这种错不报错、也不越权，只是让引用指向错误的条款 —— 比没有引用更危险。
    """
    seeded: list[dict[str, Any]] = []
    seen: set[str] = set()
    for step in checkpoint or []:
        if not isinstance(step, dict) or step.get("kind") != "tool_result":
            continue
        rows = step.get("sources")
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            chunk_id = str(row.get("chunk_id") or "")
            if not chunk_id or chunk_id in seen:
                continue
            seen.add(chunk_id)
            seeded.append(row)
    return seeded


def build_knowledge_coordinator(
    session: Any,
    *,
    object_store: ObjectStorePort,
    chat_model: ChatModelPort,
    embedder: EmbeddingPort,
    top_k: int,
    min_score: float,
    strong_score: float = 0.70,
    source_prefix: str = "",
    price_config: str = "",
    purchase: PurchaseCoordinator | None = None,
    approval: ApprovalCoordinator | None = None,
    audit: AuditTrail | None = None,
) -> KnowledgeCoordinator:
    """按一次请求的会话装配知识库用例的依赖。

    与其它 `build_*_coordinator` 同一个理由：装配只写一份，边界层与测试共用。

    `chat_model` 与 `embedder` 都是**参数**而不是在这里 new 出来的：
    测试要注入"故意引用不存在编号的假模型"与"故意给错维度的假 embedder"
    来验证两条校验，而把选实现的逻辑写死在装配里，那两条验证就只能靠真模型碰运气。
    选哪一个实现由**边界层**决定（见 `boundaries/http/knowledge.py`）。
    """
    # ============================ 两个阈值的关系要在**装配处**校验 ============================
    # `min_score` 管"能不能用检索回答"，`strong_score` 管"要不要直接回答"。
    # 若 `strong_score < min_score`，三档判据就退化成"有依据就直接答" ——
    # 弱依据那条分支**永远走不到**，而它在代码里看起来还在。
    # 这种配置错误的表现是"路由莫名其妙全走制度问答"，所以宁可启动就报。
    if strong_score and strong_score < min_score:
        raise BusinessError(
            f"KNOWLEDGE_STRONG_SCORE（{strong_score}）不能小于 "
            f"KNOWLEDGE_MIN_SCORE（{min_score}）—— "
            "否则「依据不够硬时先试 Agent」那条分支永远走不到",
            status_code=500,
            code="KNOWLEDGE_THRESHOLDS_INVERTED",
        )
    if source_prefix:
        # **必须留痕**：这是"检索范围被缩窄"的配置，而它变差的方式是
        # "助手答不上来"，看起来像知识库里没这份制度。
        logger.warning(
            "检索范围被限制在 source_key 前缀 %r 之内（KNOWLEDGE_SOURCE_PREFIX）——"
            "这个前缀之外的制度**不会**被检索到。生产环境应当留空。",
            source_prefix,
        )
    return KnowledgeCoordinator(
        knowledge=KnowledgeRepository(session),
        object_store=object_store,
        chat_model=chat_model,
        embedder=embedder,
        uow=session,
        top_k=top_k,
        min_score=min_score,
        strong_score=strong_score,
        source_prefix=source_prefix,
        price_config=price_config,
        purchase=purchase,
        approval=approval,
        # 请求会话一路传下去：Agent 运行记录要用它（见 `_agent_run` 的说明）
        session=session,
        audit=audit,
    )


__all__ = [
    "ALLOWED_CONTENT_TYPES",
    "MAX_DOC_CHARS",
    "KnowledgeCoordinator",
    "VECTOR_DIM",
    "build_knowledge_coordinator",
]
