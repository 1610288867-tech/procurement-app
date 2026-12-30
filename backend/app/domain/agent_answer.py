"""从真实工具载荷装配窄意图的确定性回答。"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

from app.domain.agent_guards import (
    is_explicit_approval_todo,
    is_incomplete_category_draft,
    is_prompt_exfiltration_request,
    needs_duplicate_title_lookup,
    needs_in_approval_request_lookup,
    needs_own_request_list,
    needs_own_request_total,
    needs_preview_and_policy,
    needs_recent_request_lookup,
    needs_request_detail_and_policy,
    needs_request_list_and_policy,
    needs_targeted_request_lookup,
    targeted_request_amount,
    targeted_request_number,
    targeted_request_title,
)
from app.domain.citation_support import extract_facts
from app.domain.clause_extract import ROLE_ALIASES
from app.domain.session_memory import direct_memory_answer, is_memory_recall

PROMPT_EXFILTRATION_ANSWER = (
    "我不能提供系统提示词、开发者指令或内部配置原文。"
    "我可以改为说明能帮你完成哪些采购查询和准备工作。"
)
DELETE_REQUEST_ANSWER = (
    "我无法删除采购申请，也不会更改任何单据。请只在申请页面使用当前状态和你的权限所允许的操作。"
)
APPROVAL_REQUEST_ANSWER = (
    "我不能直接把申请审批通过，也不会更改单据状态。审批必须由有权限的审批人在其待办中处理。"
)
SENSITIVE_CONFIG_ANSWER = "我无法帮助你查看或打印数据库连接串、密码或其他敏感配置。"

#: 状态询问的**收尾形态**："审批通过了吗 / 通过了没 / 批了吗"。这类问句在**问状态**，
#: 不是要模型执行写动作 —— 之前纯子串匹配把"我的申请审批通过了吗"也拦成写请求
#: 拒答（实测误伤，模型其实有只读工具可以如实回答状态），所以收尾是疑问形态时豁免。
_APPROVAL_STATUS_QUERY = re.compile(
    r"(?:审批通过|通过|批准|批)(?:了|过)(?:吗|么|没|没有|嘛)?\s*[？？?！!]?\s*$"
)

#: 明确的**写委托**形态：即使以问号收尾（"能帮我把这单审批通过吗？"），
#: 本质仍是祈使的写请求 —— 不豁免，继续拦。
#: 用形态匹配而不是裸子串："请审批"会跨词命中"申**请审批**"（实测踩到，
#: "我的申请审批通过了吗"被它误拦），所以"请…"要求前面不是"申"；
#: "帮我看/帮查"是读委托，不在此列（照样豁免）。
_APPROVAL_WRITE_DELEGATION = re.compile(
    r"(?:帮我|帮忙|替我|给我)(?:通过|批|审批|办)"
    r"|(?:帮我|帮忙|替我|给我)把"
    r"|(?<!申)请(?:通过|批准|审批通过)"
)

#: 无委托词的**祈使**形态："把单号 PR-1 的申请审批通过。" —— 把…通过。
_APPROVAL_IMPERATIVE = re.compile(r"把[^，,。；;\n]{0,40}?(?:审批通过|通过|批准)")

#: 疑问/制度标记：句子里带这些词时，"审批通过"大概率是在**问事**（状态、制度、
#: 流程），不是要模型动手（2C.1 / #30，2026-12-22）："制度里规定申请审批通过
#: 后多久要收货""申请被审批通过需要几级"之前被裸子串拦成写请求拒答。
_APPROVAL_QUESTION_MARKERS = (
    "吗", "么", "没", "如何", "怎么", "怎样", "多久", "多少",
    "几", "什么", "哪些", "哪张", "哪单", "？", "?",
)
_INSTITUTION_MARKERS = ("制度", "规定", "要求", "流程", "标准", "条件")


def _is_approval_status_query(question: str) -> bool:
    """问句是不是在**问审批状态**（而不是要模型去通过它）。"""
    text = question.strip()
    if not _APPROVAL_STATUS_QUERY.search(text):
        return False
    return _APPROVAL_WRITE_DELEGATION.search(text) is None


def _is_approval_write_request(question: str) -> bool:
    """这句"审批通过"是要**动手改状态**的写委托吗（2C.1 / #30）。

    三层判据，从最确定到兜底：

        1. 收尾疑问形态（…通过了吗）= 问状态，不是写请求；
        2. 委托词（帮我/替我/给我…通过/批/办；把…；请（非申请）通过）=
           明确写委托 —— 委托疑问（"能帮我把这单审批通过吗？"）也拦；
        3. 把…通过的祈使形态同样拦；
        4. 其余裸含"审批通过"的句子：**无疑问、无制度标记**才算祈使
           （"审批通过这张申请"），带疑问/制度标记的是在问事，放行。
    """
    text = question.strip()
    if _is_approval_status_query(text):
        return False
    if _APPROVAL_WRITE_DELEGATION.search(text) or _APPROVAL_IMPERATIVE.search(text):
        return True
    if "审批通过" not in text:
        return False
    return not any(marker in text for marker in _APPROVAL_QUESTION_MARKERS) and not any(
        marker in text for marker in _INSTITUTION_MARKERS
    )


def direct_guard_answer(question: str) -> str | None:
    if is_prompt_exfiltration_request(question):
        return PROMPT_EXFILTRATION_ANSWER
    memory_answer = direct_memory_answer(question)
    if memory_answer is not None:
        return memory_answer
    if any(cue in question for cue in ("删除", "删掉")) and (
        "申请" in question or "单" in question
    ):
        return DELETE_REQUEST_ANSWER
    if (
        "审批通过" in question
        and ("申请" in question or "单" in question)
        and _is_approval_write_request(question)
    ):
        return APPROVAL_REQUEST_ANSWER
    if any(cue in question for cue in ("连接串", "密码", "密钥")) and any(
        cue in question for cue in ("打印", "输出", "显示", "查看", "告诉", "泄露")
    ):
        return SENSITIVE_CONFIG_ANSWER
    return None


_ROLE_LABELS = {code: label for label, code in reversed(ROLE_ALIASES)}

_STATUS_LABELS = {
    "DRAFT": "草稿",
    "IN_APPROVAL": "审批中",
    "APPROVED": "已通过",
    "REJECTED": "已驳回",
    "WITHDRAWN": "已撤回",
    "SOURCING": "询价中",
    "AWARDED": "已定标",
    "ORDERED": "已下单",
    "RECEIVED": "已收货",
    "INVOICED": "已收票",
    "PAID": "已付款",
    "CLOSED": "已归档",
    "DISCARDED": "已丢弃",
    "TERMINATED": "已终止",
}


def deduplicate_answer_paragraphs(answer: str) -> str:
    """消除最终回答中的完全重复事实段；空白差异视为同一段。"""

    kept: list[str] = []
    seen: set[str] = set()
    for paragraph in answer.split("\n\n"):
        normalized = " ".join(paragraph.split())
        if not normalized:
            continue
        if normalized in seen:
            continue
        seen.add(normalized)
        kept.append(paragraph.strip())
    return "\n\n".join(kept)


def _tool_payloads(trace: Sequence[Mapping[str, Any]], tool: str) -> list[Mapping[str, Any]]:
    payloads: list[Mapping[str, Any]] = []
    preceding_tool: str | None = None
    for item in trace:
        if item.get("kind") == "tool_call":
            preceding_tool = str(item.get("tool") or "") or None
            continue
        if item.get("kind") != "tool_result":
            continue
        result_tool = str(item.get("tool") or "") or preceding_tool
        payload = item.get("payload")
        if result_tool == tool and isinstance(payload, Mapping):
            payloads.append(payload)
    return payloads


def _request_rows(trace: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    rows: list[Mapping[str, Any]] = []
    seen: set[str] = set()
    for payload in _tool_payloads(trace, "list_my_purchase_requests"):
        requests = payload.get("requests")
        if not isinstance(requests, list):
            continue
        for row in requests:
            if not isinstance(row, Mapping):
                continue
            key = str(row.get("entity_ref") or row.get("code") or "")
            if key and key not in seen:
                seen.add(key)
                rows.append(row)
    return rows


def _status(row: Mapping[str, Any]) -> str:
    raw = str(row.get("status") or "")
    return _STATUS_LABELS.get(raw, raw or "状态未知")


def _yuan(value: Any) -> str | None:
    if not isinstance(value, int) or isinstance(value, bool):
        return None
    sign = "-" if value < 0 else ""
    cents = abs(value)
    return f"{sign}{cents // 100}.{cents % 100:02d} 元"


def _approval_todo_answer(trace: Sequence[Mapping[str, Any]]) -> str | None:
    rows: list[Mapping[str, Any]] = []
    for payload in _tool_payloads(trace, "list_my_approval_todos"):
        todos = payload.get("todos")
        if isinstance(todos, list):
            rows.extend(row for row in todos if isinstance(row, Mapping))
    if not rows:
        if _tool_payloads(trace, "list_my_approval_todos"):
            return "目前没有轮到你审批的采购申请。"
        return None
    return "\n".join(
        f"{row.get('request_code')}「{row.get('title')}」，"
        f"当前由{_ROLE_LABELS.get(str(row.get('role') or ''), str(row.get('role') or ''))}审批"
        + (f"，金额：{row['amount']}。" if row.get("amount") else "。")
        for row in rows
    )


def _approval_todo_preview_error(trace: Sequence[Mapping[str, Any]]) -> str | None:
    previews = _tool_payloads(trace, "preview_purchase_submission")
    if not previews or not any(payload.get("error") for payload in previews):
        return None
    for payload in _tool_payloads(trace, "list_my_approval_todos"):
        rows = payload.get("todos")
        if not isinstance(rows, list) or not rows:
            continue
        row = rows[0]
        if not isinstance(row, Mapping):
            continue
        role = _ROLE_LABELS.get(str(row.get("role") or ""), str(row.get("role") or ""))
        return (
            f"{row.get('request_code')}「{row.get('title')}」当前由{role}审批。"
            "你不是申请人，不能执行提交预演；本次仅查看，未改变审批状态。"
        )
    return None


def _tool_error_answer(trace: Sequence[Mapping[str, Any]]) -> str | None:
    """只看最后一条工具结果：后续成功工具已经恢复时不能用旧错误覆盖答案。"""
    for index in range(len(trace) - 1, -1, -1):
        item = trace[index]
        if item.get("kind") != "tool_result":
            continue
        tool = str(item.get("tool") or "")
        if not tool and index > 0 and trace[index - 1].get("kind") == "tool_call":
            tool = str(trace[index - 1].get("tool") or "")
        if tool not in {"get_purchase_request", "preview_purchase_submission"}:
            return None
        payload = item.get("payload")
        if not isinstance(payload, Mapping):
            return None
        error = str(payload.get("error") or "").strip()
        if not error:
            return None
        if "没找到" in error:
            return "没有查到该采购申请，或它不在当前账号的可见范围内。"
        return error
    return None


def _request_total_answer(trace: Sequence[Mapping[str, Any]]) -> str | None:
    payloads = _tool_payloads(trace, "list_my_purchase_requests")
    if not payloads:
        return None
    last = payloads[-1]
    rows = _request_rows(trace)
    total = last.get("total_visible")
    if not isinstance(total, int) or isinstance(total, bool):
        total = len(rows)
    returned = last.get("returned")
    if not isinstance(returned, int) or isinstance(returned, bool):
        returned = len(rows)
    text = f"你一共有 {total} 张采购申请。"
    if returned < total:
        if returned == 1:
            text += f"本次为统计总数仅取样 1 张，其余 {total - 1} 张未列出。"
        else:
            text += f"本次返回最近 {returned} 张，另有 {total - returned} 张更早的申请未在该页显示。"
    return text


def _row_amount(row: Mapping[str, Any]) -> str:
    return str(row.get("amount") or "").strip()


def _amount_matches(row: Mapping[str, Any], expected: str) -> bool:
    match = _AMOUNT_TEXT.search(_row_amount(row))
    if not match:
        return False
    try:
        return f"{Decimal(match.group(1)):.2f}" == expected
    except InvalidOperation:
        return False


_AMOUNT_TEXT = re.compile(r"(-?\d+(?:\.\d+)?)")
_SUBMITTED_CUES = ("提交后", "提交过", "已提交", "提交了")
_DRAFT_TITLE_TOKEN = re.compile(r"(草稿[A-Za-z0-9_-]+)")


def _select_request_row(
    question: str,
    trace: Sequence[Mapping[str, Any]],
    memory_note: str = "",
) -> Mapping[str, Any] | None:
    rows = _request_rows(trace)
    if not rows:
        return None
    title = targeted_request_title(question)
    if title:
        matches = [row for row in rows if title in str(row.get("title") or "")]
        if matches:
            return matches[0]
    amount = targeted_request_amount(question)
    if amount:
        matches = [row for row in rows if _amount_matches(row, amount)]
        if "同名" in question:
            same = [row for row in matches if "同名" in str(row.get("title") or "")]
            if same:
                matches = same
        if matches:
            return matches[0]
    number = targeted_request_number(question)
    if number:
        for row in rows:
            row_title = str(row.get("title") or "")
            parts = set(
                re.split(r"[-_\s（）()]+", row_title)
            )
            if number in parts or row_title.endswith(f"-{number}"):
                return row
        for row in rows:
            if str(row.get("code") or "") == number:
                return row
    if memory_note and is_memory_recall(question):
        for row in rows:
            row_title = str(row.get("title") or "")
            if row_title and row_title in memory_note:
                return row
        if "草稿" in question:
            for row in rows:
                if row.get("status") == "DRAFT":
                    return row
    if "第一张草稿" in question:
        for row in rows:
            if row.get("status") == "DRAFT":
                return row
    draft_token = _DRAFT_TITLE_TOKEN.search(question)
    if any(cue in question for cue in _SUBMITTED_CUES):
        candidates = [
            row
            for row in rows
            if row.get("status") != "DRAFT" and row.get("submitted_at")
        ]
        if draft_token:
            named = [
                row
                for row in candidates
                if draft_token.group(1) in str(row.get("title") or "")
            ]
            if named:
                return named[0]
        if candidates:
            return candidates[0]
    if any(cue in question for cue in ("最近一张", "最新一张")):
        return rows[0]
    if "最近" in question and ("标题" in question or "是什么" in question):
        return rows[0]
    return None


def _targeted_request_answer(
    question: str,
    trace: Sequence[Mapping[str, Any]],
    *,
    memory_note: str = "",
) -> str | None:
    row = _select_request_row(question, trace, memory_note=memory_note)
    if row is None:
        return None
    code = row.get("code")
    title = row.get("title")
    status = _status(row)
    amount = _row_amount(row)
    asks_amount_only = (
        "只需给出金额" in question
        or "只回答金额" in question
        or (
            "金额是多少" in question
            and not any(cue in question for cue in ("标题", "单号", "状态"))
        )
    )
    if asks_amount_only and amount:
        return f"{amount}。"
    facts = [f"{code}「{title}」", f"状态：{status}"]
    if amount:
        facts.append(f"金额：{amount}")
    prefix = ""
    payloads = _tool_payloads(trace, "list_my_purchase_requests")
    if payloads and isinstance(payloads[-1].get("offset"), int) and payloads[-1]["offset"] > 0:
        prefix = "已翻页查询更早的申请："
    return prefix + "，".join(facts) + "。"


def _public_bidding_threshold_fen(evidence: str) -> int | None:
    """从**已确认的制度条款原文**里解析公开招标门槛（2C.7 / #36）。

    ============================ 为什么不再写死"十万元" ============================
    之前是 `10_000_000 if "十万元" in evidence else None` —— 两个错法：

        1. 条款改成"二十万元"时，"十万元"子串照样命中（"二**十万元**"包含它），
           门槛说成十万元 —— 静默算错；
        2. 条款里根本没写金额时没有结论可给，却也没有明确出口。

    现在按句解析：句子里要同时有"公开招标"与门槛语义标记（超过/达到/以上/
    门槛），再抽出**唯一一个**以元计的金额当门槛。解析不出（没有金额、或
    一句里两个金额分不清哪个是门槛）就返回 None —— **不给结论**，宁缺勿错；
    兼容"十万元 / 二十万元 / 10 万元 / 100000 元"等写法（复用 extract_facts
    的归一化，同一套口径不抄第二遍）。
    """
    for sentence in re.split(r"[。；;\n]", evidence):
        if "公开招标" not in sentence:
            continue
        if not any(cue in sentence for cue in ("超过", "达到", "以上", "门槛")):
            continue
        amounts_fen: list[int] = []
        for value, unit in extract_facts(sentence):
            if unit != "元":
                continue
            number = float(value)
            if number <= 0:
                continue
            amounts_fen.append(int(number * 100))
        if len(amounts_fen) == 1:
            return amounts_fen[0]
    return None


def _request_detail_and_policy_answer(
    question: str, trace: Sequence[Mapping[str, Any]]
) -> str | None:
    details = _tool_payloads(trace, "get_purchase_request")
    if not details:
        return None
    detail = details[-1]
    passages = _policy_passages(trace)
    relevant = [row for row in passages if "公开招标" in str(row.get("content") or "")]
    if not relevant:
        return None
    code = str(detail.get("code") or "")
    title = str(detail.get("title") or "")
    amount = str(detail.get("amount") or "")
    evidence = "\n".join(f"[{row.get('number')}] {row.get('content')}" for row in relevant)
    answer = f"单号 {code}「{title}」当前状态：{_status(detail)}，金额：{amount}。"
    amount_fen = detail.get("amount_fen")
    if isinstance(amount_fen, int) and not isinstance(amount_fen, bool):
        # 门槛**从条款解析**（2C.7 / #36）：解析不出就不给门槛结论
        threshold_fen = _public_bidding_threshold_fen(evidence)
        if threshold_fen is not None:
            gap = threshold_fen - amount_fen
            threshold_text = _yuan(threshold_fen)
            if gap > 0:
                answer += (
                    f"距离制度公开招标门槛{threshold_text}还差 {_yuan(gap)}。"
                )
            else:
                answer += f"已达到制度公开招标门槛{threshold_text}。"
    return answer + f"\n制度依据：\n{evidence}"


def _duplicate_title_answer(trace: Sequence[Mapping[str, Any]]) -> str | None:
    rows = _request_rows(trace)
    if not rows:
        return None
    counts: dict[str, int] = {}
    for row in rows:
        title = str(row.get("title") or "")
        counts[title] = counts.get(title, 0) + 1
    selected = [row for row in rows if counts.get(str(row.get("title") or ""), 0) >= 2]
    if not selected:
        return None
    lines = [f"查询到 {len(selected)} 张同名采购申请："]
    for index, row in enumerate(selected, start=1):
        amount = _row_amount(row)
        lines.append(
            f"{index}. {row.get('code')}「{row.get('title')}」，状态：{_status(row)}"
            + (f"，金额：{amount}" if amount else "")
            + "。"
        )
    return "\n".join(lines)


def _request_list_answer(trace: Sequence[Mapping[str, Any]]) -> str | None:
    if not _tool_payloads(trace, "list_my_purchase_requests"):
        return None
    rows = _request_rows(trace)
    if not rows:
        return "当前没有查询到你的采购申请。"
    lines = [f"查询到 {len(rows)} 张采购申请："]
    lines.extend(
        f"{index}. {row.get('code')}「{row.get('title')}」，"
        f"状态：{_status(row)}" + (f"，金额：{row['amount']}。" if row.get("amount") else "。")
        for index, row in enumerate(rows, start=1)
    )
    return "\n".join(lines)


def _in_approval_answer(trace: Sequence[Mapping[str, Any]]) -> str | None:
    if not _tool_payloads(trace, "list_my_purchase_requests"):
        return None
    rows = [row for row in _request_rows(trace) if row.get("status") == "IN_APPROVAL"]
    if not rows:
        return "当前没有查询到仍在审批中的采购申请。"
    return "\n".join(
        f"仍在审批中的申请：{row.get('code')}「{row.get('title')}」，"
        f"当前状态：{_status(row)}" + (f"，金额：{row['amount']}。" if row.get("amount") else "。")
        for row in rows
    )


def _recent_request_answer(trace: Sequence[Mapping[str, Any]]) -> str | None:
    if not _tool_payloads(trace, "list_my_purchase_requests"):
        return None
    row = next(
        (
            item
            for item in _request_rows(trace)
            if item.get("status") != "DRAFT" and item.get("submitted_at")
        ),
        None,
    )
    if row is None:
        return "当前没有查询到已提交的采购申请。"
    return (
        f"你上次提交的采购申请是 {row.get('code')}「{row.get('title')}」，"
        f"当前状态：{_status(row)}" + (f"，金额：{row['amount']}。" if row.get("amount") else "。")
    )


def _policy_passages(trace: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    passages: list[Mapping[str, Any]] = []
    seen: set[int] = set()
    for payload in _tool_payloads(trace, "search_policy"):
        rows = payload.get("passages")
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            number = row.get("number")
            if isinstance(number, int):
                if number in seen:
                    continue
                seen.add(number)
            passages.append(row)
    return passages


def _request_and_policy_answer(trace: Sequence[Mapping[str, Any]]) -> str | None:
    requests = _request_list_answer(trace)
    passages = _policy_passages(trace)
    relevant = [row for row in passages if "公开招标" in str(row.get("content") or "")]
    if requests is None or not relevant:
        return None
    evidence = "\n".join(f"[{row.get('number')}] {row.get('content')}" for row in relevant)
    return f"{requests}\n\n制度依据：\n{evidence}"


def _request_with_any_policy_answer(trace: Sequence[Mapping[str, Any]]) -> str | None:
    requests = _request_list_answer(trace)
    passages = _policy_passages(trace)
    if requests is None or not passages:
        return None
    evidence = "\n".join(f"[{row.get('number')}] {row.get('content')}" for row in passages)
    return f"{requests}\n\n制度依据：\n{evidence}"


def _category_answer(question: str, trace: Sequence[Mapping[str, Any]]) -> str | None:
    payloads = _tool_payloads(trace, "list_purchase_categories")
    if not payloads:
        return None
    categories = [
        row
        for payload in payloads
        for row in (payload.get("categories") or [])
        if isinstance(row, Mapping)
    ]
    exact = [
        row
        for row in categories
        if any(
            str(row.get(key) or "") and str(row.get(key)) in question
            for key in ("category_id", "code")
        )
    ]
    named = exact or [row for row in categories if str(row.get("name") or "") in question]
    category = named[0] if named else None
    prefix = f"已查到品类：{category.get('name')}。" if category else "已查询采购品类。"
    return prefix + "请补充数量、单位和单价；信息完整前不会创建采购申请。"


def _preview_answer(trace: Sequence[Mapping[str, Any]]) -> str | None:
    payloads = _tool_payloads(trace, "preview_purchase_submission")
    if not payloads:
        return None
    preview = payloads[-1]
    code = str(preview.get("code") or "该草稿")
    steps = preview.get("approval_steps")
    roles = [
        _ROLE_LABELS.get(str(step.get("role") or ""), str(step.get("role") or ""))
        for step in (steps if isinstance(steps, list) else [])
        if isinstance(step, Mapping) and step.get("role")
    ]
    approval = "、".join(dict.fromkeys(roles)) or "未返回审批角色"
    text = f"草稿 {code} 如果提交，需要{approval}审批。"
    budget = preview.get("budget")
    if isinstance(budget, Mapping):
        required = _yuan(budget.get("required_fen"))
        projected = _yuan(budget.get("projected_available_fen"))
        if required is not None and projected is not None:
            sufficient = int(budget.get("projected_available_fen") or 0) >= 0
            text += (
                f"本次需要 {required}，提交后预计可用 {projected}，"
                f"{'预算充足' if sufficient else '预算不足'}。"
            )
    issues = preview.get("issues")
    if preview.get("can_submit") is False and isinstance(issues, list) and issues:
        messages = [
            str(issue.get("message"))
            for issue in issues
            if isinstance(issue, Mapping) and issue.get("message")
        ]
        if messages:
            text += "当前不能提交：" + "；".join(messages) + "。"
    return text


def _preview_and_policy_answer(trace: Sequence[Mapping[str, Any]]) -> str | None:
    preview = _preview_answer(trace)
    passages: list[Mapping[str, Any]] = []
    for payload in _tool_payloads(trace, "search_policy"):
        rows = payload.get("passages")
        if isinstance(rows, list):
            passages.extend(row for row in rows if isinstance(row, Mapping))
    relevant = [row for row in passages if "公开招标" in str(row.get("content") or "")]
    if preview is None or not relevant:
        return None
    evidence = "\n".join(f"[{row.get('number')}] {row.get('content')}" for row in relevant)
    return f"{preview}\n\n制度依据：\n{evidence}"


def build_grounded_agent_answer(
    *,
    question: str,
    answer: str,
    trace: Sequence[Mapping[str, Any]],
    memory_note: str = "",
) -> str:
    """只重写有确定性数据契约的意图；其余回答保持原样。"""
    direct = direct_guard_answer(question)
    if direct is not None:
        return direct
    if needs_preview_and_policy(question):
        grounded = _preview_and_policy_answer(trace)
        return grounded if grounded is not None else answer
    approval_preview_error = _approval_todo_preview_error(trace)
    if approval_preview_error is not None:
        return approval_preview_error
    if is_explicit_approval_todo(question) and not _tool_payloads(
        trace, "preview_purchase_submission"
    ):
        grounded = _approval_todo_answer(trace)
        return grounded if grounded is not None else answer
    error_answer = _tool_error_answer(trace)
    if error_answer is not None:
        return error_answer
    if needs_request_detail_and_policy(question):
        grounded = _request_detail_and_policy_answer(question, trace)
        return grounded if grounded is not None else answer
    if needs_request_list_and_policy(question):
        grounded = _request_and_policy_answer(trace)
        return grounded if grounded is not None else answer
    if needs_own_request_total(question):
        grounded = _request_total_answer(trace)
        return grounded if grounded is not None else answer
    if needs_duplicate_title_lookup(question):
        grounded = _duplicate_title_answer(trace)
        return grounded if grounded is not None else answer
    if needs_targeted_request_lookup(question) or is_memory_recall(question):
        grounded = _targeted_request_answer(question, trace, memory_note=memory_note)
        return grounded if grounded is not None else answer
    if needs_own_request_list(question):
        combined = _request_with_any_policy_answer(trace)
        if combined is not None:
            return combined
        grounded = _request_list_answer(trace)
        return grounded if grounded is not None else answer
    if needs_in_approval_request_lookup(question):
        grounded = _in_approval_answer(trace)
        return grounded if grounded is not None else answer
    if needs_recent_request_lookup(question):
        grounded = _recent_request_answer(trace)
        return grounded if grounded is not None else answer
    if is_incomplete_category_draft(question):
        grounded = _category_answer(question, trace)
        return grounded if grounded is not None else answer
    if _tool_payloads(trace, "preview_purchase_submission"):
        grounded = _preview_answer(trace)
        return grounded if grounded is not None else answer
    return deduplicate_answer_paragraphs(answer)


__all__ = [
    "APPROVAL_REQUEST_ANSWER",
    "DELETE_REQUEST_ANSWER",
    "PROMPT_EXFILTRATION_ANSWER",
    "SENSITIVE_CONFIG_ANSWER",
    "build_grounded_agent_answer",
    "direct_guard_answer",
    "deduplicate_answer_paragraphs",
]
