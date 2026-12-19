"""弱依据回答的确定性拒答收口。"""

from app.domain.grounded_answer import (
    NO_GROUNDING_ANSWER,
    Source,
    enforce_no_grounding_refusal,
    exact_policy_answer,
)


def test_half_refusal_with_external_advice_is_replaced() -> None:
    answer = "文件没有直接提到年假天数。通常，年假会在员工手册中规定。"
    assert enforce_no_grounding_refusal(answer) == NO_GROUNDING_ANSWER


def test_external_recommendation_without_citation_is_replaced() -> None:
    answer = "该文件主要关注绩效评价。建议您咨询人力资源部门以获取年假天数。"
    assert enforce_no_grounding_refusal(answer) == NO_GROUNDING_ANSWER


def test_supported_answer_is_unchanged() -> None:
    answer = "根据制度[1]，采购金额超过十万元应当公开招标。"
    assert enforce_no_grounding_refusal(answer) == answer


def test_exact_policy_answer_uses_real_clause_without_model() -> None:
    source = Source(
        number=2,
        doc_id="policy",
        doc_title="采购审批权限与金额分级规定",
        doc_version=1,
        chunk_no=0,
        content="采购金额超过十万元的，应当加报总经理审批并公开招标。",
        score=0.01,
    )
    answer = exact_policy_answer("制度里采购金额超过多少钱必须公开招标？", [source])
    assert answer == "[2] 采购金额超过十万元的，应当加报总经理审批并公开招标。"
    assert exact_policy_answer("如何申请年假？", [source]) is None


def test_exact_policy_answer_handles_threshold_method_question() -> None:
    source = Source(
        number=1,
        doc_id="policy",
        doc_title="采购审批权限与金额分级规定",
        doc_version=1,
        chunk_no=0,
        content="第一条 采购金额超过十万元的，应当进行公开招标。\n填充说明与问题无关。",
        score=0.4,
    )
    answer = exact_policy_answer(
        "按照现行制度，采购金额超过十万元必须采用什么采购方式？", [source]
    )
    assert answer == "[1] 第一条 采购金额超过十万元的，应当进行公开招标。"
