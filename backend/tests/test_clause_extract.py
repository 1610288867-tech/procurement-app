"""条款抽取规则层的测试（A′ 第三步）：**纯函数，毫秒级**。

============================ 这批测试在钉什么 ============================
抽取错了**不会报错**：它会安静地造出一条门槛是 500 元的条款，
被人确认、进覆盖矩阵，然后长期把"该总经理批"判成"部门主管批"。

所以这批测试的重点不是"能不能抽出来"，而是**边界**：

    · 中文数字必须准（"十万元" = 10,000,000 分，不是 1,000,000）
    · 一句里两个不同金额 → **不出候选**（不猜）
    · 没写谁审 → 不出候选
    · 没有金额门槛 → 出候选但**标不可核查**（不是当成"适用于所有金额"）
    · `clause_key` 必须稳定（同一份制度重抽一次键不变）
"""

from __future__ import annotations

import pytest

from app.domain.clause import clause_key_is_valid
from app.domain.clause_extract import (
    derived_clause_key,
    extract_from_text,
    find_amounts_fen,
    find_roles,
    parse_chinese_int,
)

pytestmark = pytest.mark.unit


# ------------------------------------------------------------------ ① 中文数字


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("五", 5),
        ("十", 10),
        ("十五", 15),
        ("五十", 50),
        ("一百", 100),
        ("一百二十", 120),
        ("五千", 5_000),
        ("五万", 50_000),
        ("十万", 100_000),
        ("五十万", 500_000),
        ("一百二十万", 1_200_000),
    ],
)
def test_chinese_integers_are_exact(text: str, expected: int) -> None:
    """中文数字一出错就是**数量级**错，所以逐个钉。

    尤其是"十"开头：口语里"十万"就是 10 万（没人说"一十万"），
    写成 `number or 1` 才得到 100000；写成 `number` 会得到 0。
    """
    assert parse_chinese_int(text) == expected


def test_unparsable_chinese_returns_none() -> None:
    assert parse_chinese_int("") is None
    assert parse_chinese_int("若干") is None


# ------------------------------------------------------------------ ② 金额


def test_amounts_in_both_notations() -> None:
    """制度里"十万元"与"100000 元"同样常见 —— 只认阿拉伯数字会漏掉一半。"""
    assert find_amounts_fen("金额超过十万元的") == (10_000_000,)
    assert find_amounts_fen("金额超过 100000 元的") == (10_000_000,)
    assert find_amounts_fen("金额超过1.5万元的") == (1_500_000,)
    assert find_amounts_fen("金额超过 5000 元") == (500_000,)


def test_percentage_is_not_an_amount() -> None:
    """"百分之九十"里也有"九十"，但它不是金额 —— 不能变成一个 9000 元的门槛。"""
    assert find_amounts_fen("批次合格率低于百分之九十的") == ()


def test_two_different_amounts_are_reported() -> None:
    """一句里两个金额（区间）→ 返回两个，由调用方决定"不猜"。"""
    assert find_amounts_fen("超过一万元但不超过五万元的") == (1_000_000, 5_000_000)


# ------------------------------------------------------------------ ③ 角色


def test_longest_role_alias_wins() -> None:
    """长别名优先：`部门负责人` 不能被 `部门` 之类的短词抢先匹配成别的角色。"""
    assert find_roles("报部门负责人审批") == ("DEPT_HEAD",)
    assert find_roles("报部门主管审批") == ("DEPT_MANAGER",)
    assert find_roles("由财务负责人审核") == ("FINANCE",)


def test_roles_are_deduped_in_appearance_order() -> None:
    assert find_roles("经部门主管审核后报总经理审批") == ("DEPT_MANAGER", "GM")
    assert find_roles("总经理与总经理办公室主任") == ("GM",)


# ------------------------------------------------------------------ ④ 抽取


def test_extracts_a_typical_amount_rule() -> None:
    """最典型的一句：金额 + 义务词 + 角色。"""
    result = extract_from_text(
        text="采购金额超过十万元的，应当报总经理审批。",
        source_key="SEED-APPROVAL-AUTHORITY",
    )
    assert len(result.clauses) == 1
    clause = result.clauses[0]
    assert clause.clause_key == "SEED-APPROVAL-AUTHORITY-1"
    assert clause.condition == {"gte": ["amount_fen", 10_000_000]}
    assert clause.required_roles == ("GM",)
    assert clause.testable is True
    assert clause.testable_reason is None
    assert "十万元" in clause.source_quote, "原文必须逐字留着 —— 它是依据"


def test_two_amount_tiered_rules_become_two_clauses() -> None:
    """`；` 切开就是两条独立规定（制度里最常见的分档写法）。"""
    result = extract_from_text(
        text=(
            "采购金额超过一万元的，应当报部门负责人审批；"
            "超过十万元的，应当报总经理审批。"
        ),
        source_key="SEED-APPROVAL-AUTHORITY",
    )
    assert [clause.required_roles for clause in result.clauses] == [
        ("DEPT_HEAD",),
        ("GM",),
    ]
    assert [clause.clause_key for clause in result.clauses] == [
        "SEED-APPROVAL-AUTHORITY-1",
        "SEED-APPROVAL-AUTHORITY-2",
    ]


def test_clause_key_is_stable_across_runs() -> None:
    """重抽一次键必须不变 —— 否则"同一条规定"会变成两条，偏差报告立刻失真。"""
    first = extract_from_text(
        text="采购金额超过一万元的，应当报部门负责人审批。",
        source_key="SEED-APPROVAL-AUTHORITY",
    )
    second = extract_from_text(
        text="采购金额超过一万元的，应当报部门负责人审批。",
        source_key="SEED-APPROVAL-AUTHORITY",
    )
    assert first.clauses[0].clause_key == second.clauses[0].clause_key


def test_clause_without_an_amount_is_kept_but_not_testable() -> None:
    """没有金额门槛：出候选，但**标不可核查**并写原因。

    刻意不把它当成"适用于所有金额"：那只是最常见的一种解读，
    而"所有采购都必须总经理批"这种极端条款真出现时，猜错代价很大。
    """
    result = extract_from_text(
        text="总经理应当对重大采购事项作出审批决定。",
        source_key="SEED-DUTIES",
    )
    assert len(result.clauses) == 1
    clause = result.clauses[0]
    assert clause.required_roles == ("GM",)
    assert clause.testable is False
    assert clause.testable_reason is not None and "金额门槛" in clause.testable_reason


def test_ambiguous_amounts_produce_no_candidate() -> None:
    """一句里两个金额（区间）→ **不出候选**，并在 `skipped` 里说清原因。

    出一个猜错的门槛比不出更糟：它会被人确认，然后一直算错。
    """
    result = extract_from_text(
        text="采购金额超过一万元但不超过五万元的，应当报部门负责人审批。",
        source_key="SEED-APPROVAL-AUTHORITY",
    )
    assert result.clauses == ()
    assert len(result.skipped) == 1
    assert "分不清哪个是门槛" in result.skipped[0][1]


def test_sentence_without_a_role_is_skipped_with_a_reason() -> None:
    """提到流程但没写谁审 → 跳过，且原因要能被人读懂（不是"未匹配"）。"""
    result = extract_from_text(
        text="采购档案应当完整保存三年。",
        source_key="SEED-ARCHIVE",
    )
    assert result.clauses == ()
    assert result.skipped
    reasons = " ".join(reason for _, reason in result.skipped)
    assert "没有指明审批角色" in reasons or "不是义务" in reasons


def test_sentences_without_a_deontic_marker_are_skipped() -> None:
    """背景描述不是规定 —— 不能变成条款。"""
    result = extract_from_text(
        text="本办法适用于总部及各分子公司的采购活动。",
        source_key="SEED-SCOPE",
    )
    assert result.clauses == ()
    assert "不是义务" in result.skipped[0][1]


def test_start_index_keeps_keys_continuous_across_chunks() -> None:
    """分块抽取时序号要接着数，不能每块从 1 开始（否则键会撞）。"""
    result = extract_from_text(
        text="超过十万元的，应当报总经理审批。",
        source_key="SEED-APPROVAL-AUTHORITY",
        start_index=4,
    )
    assert result.clauses[0].clause_key == "SEED-APPROVAL-AUTHORITY-4"


# ------------------------------------------------------------------ ⑤ 标识与切句


def test_clause_key_derivation_falls_back_for_chinese_source_keys() -> None:
    """中文来源键推不出合法键时退回稳定散列 —— 难看但**稳定**，比每次换键好。"""
    key = derived_clause_key("紧急采购管理办法", 1)
    assert key is not None and clause_key_is_valid(key)
    assert key == derived_clause_key("紧急采购管理办法", 1), "必须确定，不能每次不同"
    assert key != derived_clause_key("供应商管理办法", 1)


def test_clause_key_derivation_keeps_ascii_keys_readable() -> None:
    assert derived_clause_key("seed-approval-authority", 2) == "SEED-APPROVAL-AUTHORITY-2"


def test_two_chinese_source_keys_must_not_collide() -> None:
    """**两个中文来源键不能推出同一个键**（实测踩过）。

    早期实现只取 ASCII 片段做基名，于是 `SEED-比价与定标规则` 与
    `SEED-紧急采购管理办法` 都推成 `SEED-1` —— 写库时第二条被当成"已存在"
    而**静默跳过**：矩阵里少了半份制度，没有任何报错。
    """
    left = derived_clause_key("SEED-比价与定标规则", 1)
    right = derived_clause_key("SEED-紧急采购管理办法", 1)
    assert left is not None and right is not None
    assert left != right


def test_short_headings_never_become_clauses() -> None:
    """章标题不占候选名额。

    刻意**不**用"长度阈值丢掉标题"：多短算短是个拍出来的数，而
    "标题里没有义务词"是一个确定的事实。所以断言的是**结果**
    （恰好一条条款，标题落进 `skipped` 且原因是"不是义务"），不是切句数。
    """
    result = extract_from_text(
        text="第一章 总则。采购金额超过十万元的，应当报总经理审批。",
        source_key="SEED-APPROVAL-AUTHORITY",
    )
    assert len(result.clauses) == 1
    reasons = [reason for quote, reason in result.skipped if "总则" in quote]
    assert reasons and "不是义务" in reasons[0]
