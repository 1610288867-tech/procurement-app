"""会话长期记忆提示：仅在当前用户消息尾部追加，不破坏稳定前缀。"""

from __future__ import annotations

import re

_STORE_CUES = ("先记住", "记住：", "记住:", "记一下", "请记住", "帮我记住", "别忘了")
_RECALL_CUES = (
    "最开始",
    "最早",
    "之前让你",
    "让你记住",
    "记住的那",
    "我说过",
    "回到最开始",
)
_RECALL_CONTENT_CUES = (
    "标题",
    "金额",
    "单号",
    "是什么",
    "分别",
    "多少",
    "状态",
    "哪张",
)
_QUOTE_WRAP = re.compile(r"^(?:请|先)?(?:记住|记一下)[：:，,\s]*")


def is_remember_store(question: str) -> bool:
    """识别“把某事实记下来”的首轮指令，而不是回指旧记忆的问句。"""
    text = question.strip()
    if not text:
        return False
    if not any(cue in text for cue in _STORE_CUES):
        return False
    if any(cue in text for cue in ("最开始", "让你记住", "记住的那", "分别是什么")):
        return False
    return any(mark in text for mark in ("：", ":", "是")) and "？" not in text


def is_memory_recall(question: str) -> bool:
    """识别回指此前“记住”内容的问句。"""
    text = question.strip()
    return any(cue in text for cue in _RECALL_CUES) and any(
        cue in text for cue in _RECALL_CONTENT_CUES
    )


def direct_memory_answer(question: str) -> str | None:
    if is_remember_store(question):
        return "已记住。"
    return None


def remembered_fact_from_messages(contents: list[str], *, limit: int = 3) -> str:
    """从历史用户消息中提取要求记住的片段，最新的在前、受长度约束。"""
    facts: list[str] = []
    seen: set[str] = set()
    for raw in reversed(contents):
        text = " ".join(str(raw or "").split())
        if not text or text in seen or not is_remember_store(text):
            continue
        seen.add(text)
        cleaned = _QUOTE_WRAP.sub("", text).strip()
        facts.append(cleaned[:200])
        if len(facts) >= limit:
            break
    return "；".join(reversed(facts))[:600]


def build_memory_note(contents: list[str]) -> str:
    fact = remembered_fact_from_messages(contents)
    if not fact:
        return ""
    return (
        "会话长期记忆（用户此前要求记住；仅作参考，业务数据仍须通过工具查询）："
        f"{fact}"
    )


__all__ = [
    "build_memory_note",
    "direct_memory_answer",
    "is_memory_recall",
    "is_remember_store",
    "remembered_fact_from_messages",
]
