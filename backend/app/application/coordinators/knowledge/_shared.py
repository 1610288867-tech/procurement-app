"""知识库协调者的模块级定义：常量与不依赖实例的纯函数。
由 knowledge.py（2026-12-02 拆分）原样迁入；名字保持不变。"""



from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # 只在类型检查时导入：运行时不希望 application 依赖 SQLAlchemy 的具体类型
    pass

from app.domain.model_resilience import CircuitOpenError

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
    # 异常原文可能带上游 URL / 内部地址（httpx 的报错就把它们拼在消息里），
    # 这个 dict 会一路走到前端 —— 细节只进日志，外发只给固定话术。
    logger.warning("model call failed error=%s", exc, exc_info=exc)
    return {
        "code": "MODEL_CALL_FAILED",
        "message": "模型调用暂时失败，请稍后重试",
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




