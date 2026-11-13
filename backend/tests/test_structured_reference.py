"""H-004：结构化指代校验的单元测试。

核心样本来自 2026-10-15 的实测：模型答“第四章第三条”，而来源在“第二章第三条”。
其余用例守的是**误报边界** —— 不可验证要跳过，不能把“片段没写章”判成“章错了”。
"""

from __future__ import annotations

import pytest

from app.domain.grounded_answer import Source
from app.domain.structured_reference import (
    check_structured_references,
    extract_structural_refs,
)

pytestmark = pytest.mark.unit


def _source(
    number: int = 1,
    content: str = "第二章 采购方式\n第三条 采购金额超过十万元的，应当公开招标。",
    title: str = "采购管理办法",
    chunk_no: int = 0,
) -> Source:
    return Source(
        number=number,
        doc_id=f"doc-{number}",
        doc_title=title,
        doc_version=1,
        chunk_no=chunk_no,
        content=content,
        score=0.9,
    )


def test_real_invented_chapter_is_reported() -> None:
    answer = "根据[1]中的第四章第三条，采购金额超过十万元的应当公开招标。"
    problems = check_structured_references(answer, [_source()])

    assert len(problems) == 1
    problem = problems[0]
    assert problem.kind == "章"
    assert problem.claimed == 4
    assert problem.available == (2,)
    assert problem.citations == (1,)
    assert "第4章" in problem.message
    assert "第2章" in problem.message


def test_matching_chapter_and_article_passes() -> None:
    answer = "根据[1]的第二章第三条，采购金额超过十万元的应当公开招标。"
    assert check_structured_references(answer, [_source()]) == []


def test_missing_chapter_marker_is_unverifiable_not_wrong() -> None:
    # 片段从“第三条”开始，没有章标题 → 不能因为“没看到第二章”就判“第四章错”。
    source = _source(content="第三条 采购金额超过十万元的，应当公开招标。")
    answer = "根据[1]的第四章第三条，应当公开招标。"
    assert check_structured_references(answer, [source]) == []


def test_union_of_cited_sources() -> None:
    sources = [
        _source(number=1, content="第二章 采购方式\n第三条 金额超过十万元的应当招标。"),
        _source(
            number=2,
            content="第四章 监督管理\n第九条 违反本办法的，责令改正。",
            chunk_no=1,
        ),
    ]
    answer = "根据[1][2]的第四章，金额超过十万元的应当招标。"
    assert check_structured_references(answer, sources) == []


def test_arabic_and_fullwidth_numbers() -> None:
    answer = "根据[1]的第4章和第９条。"
    problems = check_structured_references(answer, [_source()])

    kinds = {(problem.kind, problem.claimed) for problem in problems}
    assert ("章", 4) in kinds
    assert ("条", 9) in kinds


def test_other_document_title_is_skipped() -> None:
    # 引外部法规的条号，不是在被引来源里找；不该误报。
    answer = "《招标投标法》第四十条与[1]的规定不一致。"
    assert check_structured_references(answer, [_source()]) == []


def test_same_document_title_is_checked() -> None:
    answer = "根据《采购管理办法》第四条[1]，金额门槛是十万元。"
    problems = check_structured_references(answer, [_source()])

    assert len(problems) == 1
    assert problems[0].kind == "条"
    assert problems[0].claimed == 4


def test_no_citation_means_not_checked() -> None:
    answer = "第四章第三条规定金额超过十万元应当招标。"
    assert check_structured_references(answer, [_source()]) == []


def test_section_and_paragraph_are_not_checked() -> None:
    answer = "根据[1]的第四节第二款第三条，应当招标。"
    assert check_structured_references(answer, [_source()]) == []


def test_article_mismatch_is_reported() -> None:
    answer = "根据[1]的第九条，应当招标。"
    problems = check_structured_references(answer, [_source()])

    assert len(problems) == 1
    assert problems[0].kind == "条"
    assert problems[0].claimed == 9
    assert problems[0].available == (3,)


def test_multiple_claims_in_one_sentence() -> None:
    answer = "根据[1]的第四章第九条，应当招标。"
    problems = check_structured_references(answer, [_source()])

    assert {(problem.kind, problem.claimed) for problem in problems} == {
        ("章", 4),
        ("条", 9),
    }


def test_extract_refs_normalizes_numbers_and_keeps_all_kinds() -> None:
    refs = extract_structural_refs("第 四 章、第１２条、第四节、第二款")

    assert [(ref.kind, ref.number) for ref in refs] == [
        ("章", 4),
        ("条", 12),
        ("节", 4),
        ("款", 2),
    ]
