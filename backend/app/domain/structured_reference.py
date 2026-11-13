"""结构化指代校验（H-004）：**引用编号真 ≠ 引用位置真**。

实测（2026-10-15）：真模型答“根据[1]中的**第四章第三条**”，而 `[1]` 的原文在
`第二章第三条`。编号是真的、片段是真的，只有“第几章第几条”是编的 ——
既有的两层校验都只看片段内容，不看这种**结构化指代**。

本模块是第三层：把回答里的 `第X章 / 第Y条` 与**它引用的那些片段**里的章条比对。

============================ 三条“宁可漏检、不误报”的边界 ============================
1. **只查同一句**：句子必须同时含 `[n]` 与结构指代。跨句的“根据[1]……下一句说第四章”
   不查（v1 漏检，记为边界）；这样不会把别处的指代硬算到这次引用头上。
2. **只查章 / 条**：`节 / 款 / 项` 粒度太细，误报高，v1 不做。
3. **不可验证就跳过**：被引片段里**没有出现过同类标记**（例如片段从章中间开始），
   就不判 —— 片段无法证伪的声称，猜它错会制造假阳性。

另外：如果指代前面紧挨着**另一份文件的书名号**（`《招标投标法》第四十条`），
而它不是被引来源的标题，就跳过 —— 那是在引外部法规，不是在说这次来源。

结论只用于“记问题 + 提示 + 统计”，**不阻断、不重生成**（与既有两层同一策略）。
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

from app.domain.clause_extract import parse_chinese_int
from app.domain.grounded_answer import CITATION_PATTERN, Source

#: v1 只查这两类结构指代。
REF_KINDS = ("章", "条")

#: `第X章` / `第Y条`。数字允许中文、阿拉伯、全角；`第 3 条` 里的空格也认。
#: `节 / 款 / 项` 一起匹配是为了**识别后排除**（不参与比对），
#: 这样“第四节”不会被当成“第四章”误判。
_REF_PATTERN = re.compile(r"第\s*([零一二三四五六七八九十百两0-9０-９]+)\s*(章|节|条|款|项)")

#: 与 `citation_support` 同一套断句字符；`，` 不切，因为“根据[1]中的第四章第三条，……”
#: 是一个整体，切开反而会漏掉同句关系。
_SENTENCE_SPLIT = re.compile(r"[。；;！!？?\n]+")

#: 紧贴在指代前的书名号（`《招标投标法》第四十条`）。只认“到指代前刚好结束”的书名。
_TITLE_TAIL = re.compile(r"《([^》]{1,40})》\s*$")

#: 全角数字 → 半角（`第４章`）。
_FULLWIDTH_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")


@dataclass(frozen=True)
class StructuralRef:
    """回答/片段里的一处结构指代。`start` 用于判断它前面是否贴着别的书名。"""

    kind: str
    number: int
    raw: str
    start: int = 0


@dataclass(frozen=True)
class StructuralProblem:
    """一处“被片段证伪”的结构指代。"""

    sentence: str
    kind: str
    claimed: int
    available: tuple[int, ...]
    citations: tuple[int, ...]

    @property
    def message(self) -> str:
        cited = "、".join(f"[{n}]" for n in self.citations)
        available = "、".join(f"第{n}{self.kind}" for n in self.available)
        return f"回答声称{cited}是第{self.claimed}{self.kind}，但被引来源只出现{available}"


def extract_structural_refs(text: str) -> list[StructuralRef]:
    """抽出文本里所有 `第X章/节/条/款/项`（数字已归一成整数）。"""
    refs: list[StructuralRef] = []
    for match in _REF_PATTERN.finditer(text or ""):
        number = _parse_number(match.group(1))
        if number is None:
            continue
        refs.append(
            StructuralRef(
                kind=match.group(2),
                number=number,
                raw=match.group(0),
                start=match.start(),
            )
        )
    return refs


def check_structured_references(
    answer: str, sources: list[Source]
) -> list[StructuralProblem]:
    """找出“回答声称的章/条”在它引用的片段里**确实不存在**的那些句子。

    返回空列表 = 没发现问题（这**不等于**“位置一定对”：不可验证的情况会被跳过）。
    """
    if not answer or not sources:
        return []

    by_number = {source.number: source for source in sources}
    titles = {source.doc_title.strip() for source in sources}
    problems: list[StructuralProblem] = []
    seen: set[tuple[str, int, tuple[int, ...]]] = set()

    for sentence, cited in _sentences_with_citations(answer):
        if not cited:
            continue
        cited_sources = [by_number[number] for number in cited if number in by_number]
        if not cited_sources:
            continue

        refs = [
            ref
            for ref in extract_structural_refs(sentence)
            if ref.kind in REF_KINDS
            and not _ref_belongs_to_other_document(sentence, ref.start, titles)
        ]
        for kind in REF_KINDS:
            claimed = [ref for ref in refs if ref.kind == kind]
            if not claimed:
                continue

            available: set[int] = set()
            for source in cited_sources:
                available |= {
                    ref.number
                    for ref in extract_structural_refs(source.content)
                    if ref.kind == kind
                }
            if not available:
                # 片段里没有同类标记 → 不可验证。猜它错会误伤“片段从章中间开始”。
                continue

            for ref in claimed:
                if ref.number in available:
                    continue
                key = (kind, ref.number, tuple(sorted(cited)))
                if key in seen:
                    continue
                seen.add(key)
                problems.append(
                    StructuralProblem(
                        sentence=sentence,
                        kind=kind,
                        claimed=ref.number,
                        available=tuple(sorted(available)),
                        citations=tuple(sorted(cited)),
                    )
                )

    return problems


def _sentences_with_citations(answer: str) -> Iterator[tuple[str, set[int]]]:
    for raw in _SENTENCE_SPLIT.split(answer):
        sentence = raw.strip()
        if not sentence:
            continue
        cited = {int(number) for number in CITATION_PATTERN.findall(sentence)}
        yield sentence, cited


def _ref_belongs_to_other_document(
    sentence: str, start: int, titles: set[str]
) -> bool:
    """指代前紧贴的书名号如果不是被引来源的标题，就认为在说别的文件。"""
    match = _TITLE_TAIL.search(sentence[:start])
    if match is None:
        return False
    return match.group(1).strip() not in titles


def _parse_number(raw: str) -> int | None:
    cleaned = raw.translate(_FULLWIDTH_DIGITS).strip()
    if cleaned.isdigit():
        return int(cleaned)
    return parse_chinese_int(cleaned)
