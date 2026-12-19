"""多轮追问的**检索前查询改写**（阶段 8）。

============================ 为什么需要它 ============================
`follow_up` 分桶实测 Top-1 只有 **0.200**：第二轮“第三条呢”被当成一句全新的问题去嵌入，
既不知道是哪份制度，也不知道指哪一条。会话历史其实存在（`chat_messages`），
只是检索路径没用它。

============================ 为什么先用规则，不直接上模型 ============================
- 追问的形态很集中：条款号、条件、指代、业务数据四类；
- 规则是**确定性**的，能单测、能解释，也不会把“那第 2 张单子呢”改写成制度问题；
- 模型改写要额外一次调用、会慢、也会引入新的失败面。等规则证明到顶再评估。

============================ 三条边界 ============================
1. **只改检索 query**：落库、Prompt、Agent、前端显示仍用用户原话；
2. **只在有上下文时改**：没有上一轮来源、上一轮是拒答、或问句已经点名制度 → 原样返回；
3. **不碰业务数据追问**：“那第 2 张单子呢”“我的待办呢”留给已有的 Agent 短期记忆，
   硬套制度标题会把问题带偏。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: 问句里点名一份制度（书名号）——已经足够明确，不再补上下文。
_TITLE_IN_QUERY = re.compile(r"《[^》]{2,40}》")

#: “第X条”。
_CLAUSE = re.compile(r"第[一二三四五六七八九十百千零〇两0-9]+条")

#: 明确指向业务数据的名词：这类追问由 Agent 的会话历史处理，不能塞制度标题。
_BUSINESS_NOUNS = ("单子", "待办", "订单", "付款单", "发票", "供应商")

#: 表示“接着上一轮说”的提示词。
_REFERENTIAL_CUES = ("那", "那么", "还有", "再", "另外", "它", "这个", "上述", "该", "继续")

#: 制度主题词。问句出现一个**上一轮制度里没有**的主题词时，视为换话题，不补上下文。
_TOPIC_WORDS = (
    "采购",
    "工程",
    "服务",
    "IT",
    "差旅",
    "合同",
    "固定资产",
    "档案",
    "实验室",
    "专项支出",
)

#: 条件/数量提示词：`那超过二百万元呢` 这类补上制度名即可。
_CONDITION_CUES = (
    "超过",
    "低于",
    "大于",
    "小于",
    "万元",
    "元",
    "工作日",
    "年",
    "天",
)

_SMALLTALK = frozenset(
    {
        "你好",
        "您好",
        "hi",
        "hello",
        "你能做什么",
        "你能干什么",
        "你能帮我做什么",
        "你好你能帮我做什么",
        "您好你能帮我做什么",
        "你好你能做什么",
        "您好你能做什么",
    }
)

_BUSINESS_INTENT_CUES = ("申请", "单号", "待办", "订单", "付款", "发票")
_POLICY_INTENT_CUES = ("制度", "规定", "流程", "门槛", "审批权限")
_COMPOUND_CUES = ("再", "同时", "并且", "然后", "另外", "还有")

#: 长输入中的“真正问题”标记：只取最后一个标记之后的尾句。
_FOCUS_MARKERS = (
    "请只回答制度问题：",
    "请只回答问题：",
    "请回答：",
    "请问：",
    "问题：",
    "问题:",
)
_FOCUS_MIN_SOURCE_CHARS = 120
_FOCUS_MIN_TAIL_CHARS = 4


def focus_question(question: str) -> str:
    """长背景材料后提取真正问题；短问题原样返回。"""
    stripped = question.strip()
    if len(stripped) <= _FOCUS_MIN_SOURCE_CHARS:
        return stripped
    best_index = -1
    best_tail = ""
    for marker in _FOCUS_MARKERS:
        index = stripped.rfind(marker)
        if index < 0:
            continue
        tail = stripped[index + len(marker) :].strip()
        if len(tail) >= _FOCUS_MIN_TAIL_CHARS and index >= best_index:
            best_index = index
            best_tail = tail
    return best_tail[:MAX_QUERY_CHARS] if best_tail else stripped


def is_smalltalk(question: str) -> bool:
    """只识别明确的问候/能力说明问句；不把普通短问题当闲聊。"""
    normalized = re.sub(r"[\s,，。.!！?？]", "", question).lower()
    return normalized in _SMALLTALK


def needs_compound_agent(question: str) -> bool:
    """同时问业务数据与制度时交给 Agent，避免强制度检索吞掉业务半句。"""
    return (
        any(cue in question for cue in _BUSINESS_INTENT_CUES)
        and any(cue in question for cue in _POLICY_INTENT_CUES)
        and any(cue in question for cue in _COMPOUND_CUES)
    )


#: 追问清理：去掉句首连接词与句末语气词，避免把“那……呢”原样拼进检索 query。
_LEADING = re.compile(r"^(那么|那|还有|再|另外)[，,、\s]*")
_TRAILING = re.compile(r"[呢吗？?。\s]+$")

#: 改写后 query 的长度上限（与原问题上限 500 保持一致）。
MAX_QUERY_CHARS = 500


@dataclass(frozen=True)
class ConversationContext:
    """改写需要的**最小**上下文（由用例层从最近消息里取）。"""

    #: 上一轮用户问题（用于代词追问）
    previous_question: str
    #: 上一轮回答的来源标题（按引用顺序，第一条是顶分来源）
    doc_titles: tuple[str, ...]


@dataclass(frozen=True)
class RewriteResult:
    """改写结果。`reason` 是给日志与排障用的，不面向用户。"""

    query: str
    reason: str
    used_context: bool


def _pick_title(context: ConversationContext) -> str:
    """优先用上一轮问题里点名的制度，其次用上一轮来源的顶分标题。"""
    match = _TITLE_IN_QUERY.search(context.previous_question)
    if match:
        return match.group(0).strip("《》")
    for title in context.doc_titles:
        cleaned = title.strip()
        if cleaned:
            return cleaned
    return ""


def _clean_followup(question: str) -> str:
    """去掉“那……呢”的外壳；清空时退回原句。"""
    cleaned = _TRAILING.sub("", _LEADING.sub("", question.strip())).strip()
    return cleaned or question.strip()


def _mentions_other_topic(question: str, title: str) -> bool:
    return any(word in question and word not in title for word in _TOPIC_WORDS)


def rewrite_retrieval_query(
    question: str, context: ConversationContext | None
) -> RewriteResult:
    """把追问补成可检索的 query；不改写时原样返回。

    规则顺序是刻意的：**先判“不能改”，再判“怎么改”**。
    """
    original = question.strip()
    if not original:
        return RewriteResult(query=question, reason="empty", used_context=False)
    if context is None or not context.doc_titles:
        return RewriteResult(query=original, reason="no_context", used_context=False)

    # 已经点名一份制度（或问句本身出现了书名号）→ 不改写。
    if _TITLE_IN_QUERY.search(original):
        return RewriteResult(query=original, reason="explicit_title", used_context=False)

    title = _pick_title(context)
    if not title:
        return RewriteResult(query=original, reason="no_title", used_context=False)

    # 换话题：问句里出现上一轮制度没有的主题词。
    if _mentions_other_topic(original, title):
        return RewriteResult(query=original, reason="topic_switch", used_context=False)

    # 业务数据追问（“那第 2 张单子呢”）→ 不改写，交给 Agent 的会话历史。
    if any(noun in original for noun in _BUSINESS_NOUNS) and not _CLAUSE.search(original):
        return RewriteResult(query=original, reason="business_data", used_context=False)

    cleaned = _clean_followup(original)
    has_clause = bool(_CLAUSE.search(cleaned))

    # 条款追问：“第三条呢” → “《采购管理办法》第三条”。
    if has_clause:
        query = f"《{title}》{cleaned}"
        return RewriteResult(
            query=query[:MAX_QUERY_CHARS], reason="clause_follow_up", used_context=True
        )

    # 条件/数量追问：“那超过二百万元呢” → “《合同会签管理办法》超过二百万元”。
    if any(cue in cleaned for cue in _CONDITION_CUES):
        query = f"《{title}》{cleaned}"
        return RewriteResult(
            query=query[:MAX_QUERY_CHARS], reason="condition_follow_up", used_context=True
        )

    # 代词追问：“那它需要谁审批” → 上一轮问题 + 当前问句。
    if any(cue in original for cue in _REFERENTIAL_CUES):
        query = f"{context.previous_question.strip()} {cleaned}".strip()
        return RewriteResult(
            query=query[:MAX_QUERY_CHARS], reason="pronoun_follow_up", used_context=True
        )

    # 无法判断时保持原样：宁可检索到“第三条呢”的坏结果，也不要硬塞错制度。
    return RewriteResult(query=original, reason="not_follow_up", used_context=False)
