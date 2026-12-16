"""“上次那张申请”的确定性定位守卫。"""

from app.domain.agent_guards import correct_tool_calls


def test_previous_request_is_listed_before_detail() -> None:
    planned = correct_tool_calls("我上次提的采购申请现在走到哪一步了？", [])
    assert [(item.name, item.arguments) for item in planned] == [
        ("list_my_purchase_requests", {})
    ]


def test_previous_request_lookup_does_not_repeat_after_first_list() -> None:
    planned = correct_tool_calls(
        "我上次提的采购申请现在走到哪一步了？",
        [("get_purchase_request_by_reference", {"reference": "purchase-request:uuid"})],
        recent_request_listed=True,
    )
    assert [(item.name, item.arguments) for item in planned] == [
        ("get_purchase_request_by_reference", {"reference": "purchase-request:uuid"})
    ]
