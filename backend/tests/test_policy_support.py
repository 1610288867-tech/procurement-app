"""答前核对条文（阶段 4.4）的纯函数测试。

用例全部取自评测集的真实问题（`scripts/eval/knowledge_eval_cases.json` 的
`U-*` 与 `F-*`）—— 单测里放"看起来合理"的句子没有意义，
这里的判据就是"评测集里那几条能不能被拦住、正常问题会不会被误伤"。
"""

from __future__ import annotations

import pytest

from app.domain.policy_support import (
    ATTRIBUTE_TERMS,
    missing_attributes,
    supports_question,
)

pytestmark = pytest.mark.unit

#: 近义但无档（应当被拦）：问题问的量化属性不在下面这段条文里。
NEAR_MISS = [
    ("工程类采购的质保金比例是多少？", "工程类采购金额超过 50 万元的，应当公开招标。"),
    ("固定资产的折旧年限是几年？", "固定资产单价 2000 元以上的，每年盘点一次。"),
    ("服务类采购需要交履约保证金吗？", "服务类采购金额超过 30 万元的，应当竞争性磋商。"),
    ("IT 类设备必须采购哪个品牌？", "IT 类采购金额超过 20 万元的，签约前做安全评估。"),
    (
        "采购金额超过一亿元的，需要经过董事会审批吗？",
        "采购金额超过 1000 万元的，由总经理审批。",
    ),
]

#: 可以回答（同一条文里确实写了那个属性）。
ANSWERABLE = [
    ("采购金额超过十万元的，应当采用什么方式？", "采购金额超过十万元的，应当公开招标。"),
    ("固定资产单价多少以上要计入固定资产？", "固定资产单价 2000 元以上的，计入固定资产。"),
    ("工程变更累计超过多少需要重新审批？", "工程变更累计超过合同价 10% 的，需要重新审批。"),
    ("合同金额超过多少必须法务会签？", "合同金额超过 50 万元的，必须法务会签。"),
]


@pytest.mark.parametrize(("question", "evidence"), NEAR_MISS)
def test_near_miss_questions_are_blocked(question: str, evidence: str) -> None:
    assert supports_question(question, [evidence]) is False
    missing = missing_attributes(question, [evidence])
    assert missing, "拒绝时必须说清缺的是哪个属性"


@pytest.mark.parametrize(("question", "evidence"), ANSWERABLE)
def test_answerable_questions_pass(question: str, evidence: str) -> None:
    assert supports_question(question, [evidence]) is True


def test_attribute_can_live_in_any_one_of_the_evidence_rows() -> None:
    """多条片段时，只要**有一条**提到那个属性就算有 —— 否则会误拒正常问题。"""
    question = "固定资产的折旧年限是几年？"
    evidences = [
        "固定资产单价 2000 元以上的，计入固定资产。",
        "折旧年限：房屋 20 年，设备 5 年。",
    ]
    assert supports_question(question, evidences) is True


def test_question_without_attribute_terms_is_not_blocked() -> None:
    assert supports_question("采购验收由哪些部门共同完成？", ["任意条文"]) is True


def test_attribute_terms_are_not_empty_and_unique() -> None:
    assert ATTRIBUTE_TERMS, "空清单等于这个检查不存在"
    assert len(set(ATTRIBUTE_TERMS)) == len(ATTRIBUTE_TERMS)
