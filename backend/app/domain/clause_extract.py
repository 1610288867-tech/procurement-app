"""从制度原文里抽"金额 → 审批角色"条款的**规则层**（A′）。

============================ 为什么先做规则，不先接模型 ============================
Policy→Tests 的实测（见 [先例与定位](../../../docs/ai/先例与定位.md) 3.①）：
"这句里有条款"判得不错，但**条款字段填对**的 slot 级相似度只有 0.24–0.39。
也就是说模型很擅长**找出义务句**，很不擅长**把条件与角色填准**。

而我们要抽的正是"填准"的那部分：金额门槛、审批角色。这两样在中文制度里
有很强的书写惯性（"金额超过十万元"、"报总经理审批"），**规则能做到确定、可复核、
不花钱、离线可测**。模型留给它擅长的部分：判断哪句是义务句（留给下一版）。

所以本模块是纯函数：不碰数据库、不碰模型、不读任何文件。

============================ 它刻意克制的地方 ============================
① **一句话只认一个金额**。一句里出现两个不同金额（"超过一万元但不超过五万元"）
   时，规则无法判断哪个是门槛 —— 记为"金额有歧义"，**不出候选**。
   出一个猜错的门槛，比不出更糟：它会被确认、然后进覆盖矩阵，从此一直算错。
② **不猜角色**。句子提到"审批"但没写谁审 → 记"未指明审批角色"，不出候选。
③ **中文数字也要认**。制度里"十万元"与"100000 元"同样常见，
   而只认阿拉伯数字的实现会在真语料上**静默抽出 0 条**。

============================ 它不做但需要知道的事 ============================
本模块只认"一句话里同时出现 金额 + 角色 + 义务词"。这在中文制度里是最常见的形状，
但**不是唯一形状**：跨句的（"分级如下：…"）、表格形的、引用其他条款的，都抽不到。
这些不是 bug，是"规则层的能力边界"，所以每次抽取都要把**跳过的句数与原因**报出来 ——
否则"抽到 0 条"会被误读成"制度里没有规定"。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.domain.clause import clause_key_is_valid

#: 角色别名词表：**中文写法 → 系统里的角色码**。
#:
#: 顺序有意义：匹配时按**别名长度从长到短**试，否则"部门主管"会先被"主管"吃掉一半。
#: 词表故意短：每个词都要有人维护，而错配（把"财务"认成 `DEPT_MANAGER`）
#: 会让条款与策略的比对指向错误的层级。
ROLE_ALIASES: tuple[tuple[str, str], ...] = (
    ("总经理", "GM"),
    ("总经办", "GM"),
    ("分管副总", "DEPT_HEAD"),
    ("分管领导", "DEPT_HEAD"),
    ("部门负责人", "DEPT_HEAD"),
    ("部门经理", "DEPT_MANAGER"),
    ("部门主管", "DEPT_MANAGER"),
    ("主管领导", "DEPT_MANAGER"),
    ("采购专员", "PROCUREMENT"),
    ("采购部门", "PROCUREMENT"),
    ("采购人员", "PROCUREMENT"),
    ("采购部", "PROCUREMENT"),
    ("财务负责人", "FINANCE"),
    ("财务部门", "FINANCE"),
    ("财务部", "FINANCE"),
    ("财务", "FINANCE"),
)

#: 义务/禁止标记。**没有它就不是"规定"**，是背景描述（"本办法适用于……"）。
DEONTIC_MARKERS: tuple[str, ...] = ("应当", "必须", "不得", "应予", "须", "需")

#: 句子的切分点。`；` 也要切：制度里"……；……"经常是**两条独立规定**。
_SENTENCE_SPLIT = re.compile(r"[。；;！!？?\n]+")

#: 阿拉伯数字金额：`100000 元` / `1.5 万元` / `30万元`。
_AMOUNT_ARABIC = re.compile(r"(\d+(?:\.\d+)?)\s*(亿|万|千)?\s*元")

#: 中文数字金额：`十万元` / `五千元` / `一百二十万 元`。
_AMOUNT_CHINESE = re.compile(r"([零一二三四五六七八九十百千万亿两]+)\s*(?:元)")

_UNIT_FACTOR: dict[str, int] = {"亿": 100_000_000, "万": 10_000, "千": 1_000}

_CN_DIGITS: dict[str, int] = {
    "零": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_CN_UNITS: dict[str, int] = {"十": 10, "百": 100, "千": 1_000}
_CN_BIG: dict[str, int] = {"万": 10_000, "亿": 100_000_000}

#: 由来源键推 `clause_key` 时**不会被丢掉**的字符（分隔符，规范成 `-` 即可）。
#: 只要出现这张表之外的字（中文、括号…），就必须把整键散列拼进基名 ——
#: 见 `derived_clause_key` 里那个"两份制度撞成同一个键"的说明。
_LOSSLESS_KEY = re.compile(r"^[A-Za-z0-9 _.\-]+$")


@dataclass(frozen=True)
class ExtractedClause:
    """一条**候选**条款。注意：它还没被人确认，不能参与核查。"""

    clause_key: str
    #: 原文那句话（逐字）。它是"依据"，必须能让人一眼核对。
    source_quote: str
    #: 给人读的要求（第一版就是原文那句，去掉了首尾空白）。
    requirement: str
    #: 与 `approval_policy.when` 同一套受限表达式。
    condition: dict[str, Any]
    required_roles: tuple[str, ...]
    #: 能不能被机械核查。为假时必须给原因（界面上要能和"没问题"分开）。
    testable: bool
    testable_reason: str | None = None


@dataclass(frozen=True)
class ExtractionResult:
    clauses: tuple[ExtractedClause, ...] = ()
    #: 没出候选的句子及原因：`(句子摘录, 原因)`。**必须报给用户看** ——
    #: 否则"抽到 0 条"会被读成"制度里没有规定"。
    skipped: tuple[tuple[str, str], ...] = field(default_factory=tuple)

    @property
    def sentences_seen(self) -> int:
        return len(self.clauses) + len(self.skipped)


# ------------------------------------------------------------------ 数字


def parse_chinese_int(text: str) -> int | None:
    """把 `五十` / `一百二十` / `十五` 这类中文数字转成整数；认不出返回 `None`。

    只处理"万/亿/十/百/千 + 零到九"的组合，不处理小数与"百分之"。
    规则简单，但**必须精确**：金额门槛错一个数量级，条款会把该总经理批的
    说成部门主管批 —— 而且它会被确认、进矩阵、一直算错。
    """
    if not text:
        return None
    total = 0
    section = 0
    number = 0
    seen_any = False
    for char in text:
        if char in _CN_DIGITS:
            number = _CN_DIGITS[char]
            seen_any = True
        elif char in _CN_UNITS:
            unit = _CN_UNITS[char]
            # "十" 开头 = 10（口语里"十万"就是 10 万，不会有人说"一十万"）
            section += (number or 1) * unit
            number = 0
            seen_any = True
        elif char in _CN_BIG:
            section = (section + number) * _CN_BIG[char]
            total += section
            section = 0
            number = 0
            seen_any = True
        else:
            return None
    if not seen_any:
        return None
    return total + section + number


def find_amounts_fen(text: str) -> tuple[int, ...]:
    """一句话里出现的**所有**金额（单位：分），按出现顺序、去重。

    返回多个不同值就是"门槛有歧义"—— 调用方不该猜，直接不出候选。
    """
    found: list[int] = []
    for match in _AMOUNT_ARABIC.finditer(text):
        value = float(match.group(1))
        factor = _UNIT_FACTOR.get(match.group(2) or "", 1)
        found.append(int(round(value * factor * 100)))
    for match in _AMOUNT_CHINESE.finditer(text):
        raw = match.group(1)
        # ⚠️ 只有单位、没有数字的匹配要丢掉（实测踩到）："1.5万元" 里
        # "万元" 这两个字会单独命中中文金额，解析成 0 → 于是一句话里多出一个
        # "0 元" 的门槛，`find_amounts_fen` 返回两个值，抽取器判成"金额有歧义"
        # 而**不出候选**。表面上什么都没发生，实际整条"1.5 万元"的规定被静默丢弃。
        if all(char in _CN_BIG for char in raw):
            continue
        integer = parse_chinese_int(raw)
        if integer is not None:
            found.append(integer * 100)
    seen: set[int] = set()
    unique: list[int] = []
    for value in found:
        if value not in seen:
            seen.add(value)
            unique.append(value)
    return tuple(unique)


def find_roles(text: str) -> tuple[str, ...]:
    """句子里的审批角色（去重、按出现顺序）。长别名优先，避免被短别名抢先匹配。"""
    remaining = text
    hits: list[tuple[int, str]] = []
    for alias, code in sorted(ROLE_ALIASES, key=lambda item: len(item[0]), reverse=True):
        index = remaining.find(alias)
        while index >= 0:
            hits.append((index, code))
            # 抹掉已匹配的片段，避免"部门负责人"再被"财务"之类的短词重复计一次
            remaining = remaining[:index] + "\0" * len(alias) + remaining[index + len(alias) :]
            index = remaining.find(alias)
    ordered: list[str] = []
    for _, code in sorted(hits):
        if code not in ordered:
            ordered.append(code)
    return tuple(ordered)


def has_deontic(text: str) -> bool:
    return any(marker in text for marker in DEONTIC_MARKERS)


# ------------------------------------------------------------------ 标识


def derived_clause_key(source_key: str, index: int) -> str | None:
    """由"制度来源键 + 第几条"推出 `clause_key`；推不出返回 `None`。

    ============================ 为什么由机器生成 ============================
    `clause_key` 要出现在四个地方（回答引用、策略步骤、审批任务、偏差报告），
    所以它必须**稳定**：同一份制度重新抽一次，键不能变。由 `source_key` + 序号
    派生天然满足这一点（`source_key` 本身已经是稳定的唯一标识）。

    中文标题推不出合法的键（`clause_key_is_valid` 只认大写字母数字）——
    那时退回 `CL-<文档键的 4 位散列>-<序号>`：不好看，但**稳定且唯一**。
    宁可难看，也不要"每次抽取换一个键"。

    ⚠️ **实测踩到的坑**：这一步早期只取来源键里的 ASCII 片段做基名，于是
    `SEED-比价与定标规则` 与 `SEED-紧急采购管理办法` **都**推成 `SEED-1` ——
    两份不同制度的条款撞成同一个键。写库时第二条被当成"已存在"而**静默跳过**，
    覆盖矩阵里少了半份制度而没有任何报错。所以：**只要来源键里有被丢掉的字符，
    就必须把整键的散列拼进基名**。
    """
    if index < 1:
        return None
    slots = re.findall(r"[A-Za-z0-9]+", source_key)
    base = "-".join(slot.upper() for slot in slots)
    # 整键的稳定散列（同一个键永远同一个值）
    digest = 0
    for char in source_key:
        digest = (digest * 131 + ord(char)) % (16**4)
    hashed = f"{digest:04X}"
    if not base:
        base = f"CL-{hashed}"
    elif not _LOSSLESS_KEY.match(source_key):
        # 有字符**真的被丢掉**（中文、括号…）→ 必须加散列，否则不同文档会撞键。
        # 只被规范化、没被丢掉的分隔符（`-` / `_` / 空格 / `.`）不算 ——
        # 否则 `SEED-APPROVAL-AUTHORITY` 这种本来干净的键也会被迫变丑。
        base = f"{base}-{hashed}"
    candidate = f"{base}-{index}"
    if len(candidate) > 64:
        # 太长的来源键只取尾部（尾部通常是区分度更高的部分）
        candidate = candidate[-64:].lstrip("-")
    return candidate if clause_key_is_valid(candidate) else None


# ------------------------------------------------------------------ 抽取


def split_sentences(text: str) -> list[str]:
    """按中英文句读切句，丢掉空段与过短的段（"第一章 总则"这类标题会留下）。"""
    pieces = [piece.strip() for piece in _SENTENCE_SPLIT.split(text)]
    return [piece for piece in pieces if len(piece) >= 6]


def extract_from_text(
    *, text: str, source_key: str, start_index: int = 1
) -> ExtractionResult:
    """从一段制度原文里抽候选条款。

    `start_index` 是这份制度里**已经抽到第几条**：调用方按块循环时把它传进来，
    这样同一条款在库里只有一条记录（键稳定），不会因为分块边界被抽两遍。
    """
    clauses: list[ExtractedClause] = []
    skipped: list[tuple[str, str]] = []
    index = start_index

    for sentence in split_sentences(text):
        roles = find_roles(sentence)
        if not has_deontic(sentence):
            skipped.append((sentence, "不是义务/禁止句（没有'应当/必须/不得'这类义务词）"))
            continue
        if not roles:
            skipped.append((sentence, "没有指明审批角色（提到流程但没写谁审）"))
            continue
        amounts = find_amounts_fen(sentence)
        if len(amounts) > 1:
            skipped.append(
                (
                    sentence,
                    f"一句里有 {len(amounts)} 个不同金额 {[a // 100 for a in amounts]} 元，"
                    "规则分不清哪个是门槛 —— 不猜",
                )
            )
            continue
        key = derived_clause_key(source_key, index)
        if key is None:
            skipped.append((sentence, f"由来源键 {source_key!r} 推不出合法的 clause_key"))
            continue

        if amounts:
            condition: dict[str, Any] = {"gte": ["amount_fen", amounts[0]]}
            reason = None
            testable = True
        else:
            # 没有金额门槛：默认按"全金额"存，但**不参与核查**。
            # 这里刻意不把它当成"适用于所有金额"—— 那只是最常见的一种解释，
            # 而"所有采购都必须总经理批"这种极端条款真出现时，猜错代价很大。
            condition = {"gte": ["amount_fen", 0]}
            reason = "没有识别到金额门槛，无法确定适用面（按全金额存，但不参与核查）"
            testable = False

        clauses.append(
            ExtractedClause(
                clause_key=key,
                source_quote=sentence,
                requirement=sentence,
                condition=condition,
                required_roles=roles,
                testable=testable,
                testable_reason=reason,
            )
        )
        index += 1

    return ExtractionResult(clauses=tuple(clauses), skipped=tuple(skipped))


__all__ = [
    "DEONTIC_MARKERS",
    "ROLE_ALIASES",
    "ExtractedClause",
    "ExtractionResult",
    "derived_clause_key",
    "extract_from_text",
    "find_amounts_fen",
    "find_roles",
    "has_deontic",
    "parse_chinese_int",
    "split_sentences",
]
