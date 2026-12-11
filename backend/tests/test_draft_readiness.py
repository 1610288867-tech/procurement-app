"""阶段 4：C-04 建单前置状态的确定性判定。"""

import pytest

from app.domain.draft_readiness import DraftReadiness, assess_draft_readiness

pytestmark = pytest.mark.unit


def test_incomplete_batch_request_reports_only_missing_fields() -> None:
    result = assess_draft_readiness(
        "按品类 11111111-1111-1111-1111-111111111111 买一批电脑，"
        '用途填“新员工设备”，但我还没想好数量和单价。先别创建。',
        category_id="11111111-1111-1111-1111-111111111111",
        draft_intent={"purpose": "新员工设备"},
    )

    assert result == DraftReadiness(
        category_known=True,
        title_known=False,
        purpose_known=True,
        quantity_known=False,
        unit_known=False,
        unit_price_known=False,
        needed_on_known=False,
        allow_create=False,
        missing_fields=(
            "title",
            "quantity",
            "unit",
            "unit_price",
            "needed_on",
        ),
    )


def test_complete_request_is_allowed() -> None:
    result = assess_draft_readiness(
        "帮我建一张草稿：用途填“评测”，买 5 台笔记本电脑，"
        "单价 10000.00 元/台，需求日期 2026-12-20。",
        category_id="22222222-2222-2222-2222-222222222222",
        draft_intent={
            "title": "评测笔记本电脑",
            "purpose": "评测",
            "quantity": 5,
            "unit": "台",
            "unit_price_fen": 1_000_000,
            "needed_on": "2026-12-20",
        },
    )

    assert result.allow_create is True
    assert result.missing_fields == ()


def test_missing_category_or_required_form_purpose_blocks_creation() -> None:
    result = assess_draft_readiness(
        "买 5 台电脑，单价 10000.00 元/台，需求日期 2026-12-20。",
        category_id=None,
        draft_intent={"purpose": "评测"},
    )

    assert result.category_known is False
    assert result.allow_create is False
    assert "category_id" in result.missing_fields


def test_all_fields_are_missing_without_intent() -> None:
    result = assess_draft_readiness("买一批电脑。", category_id=None)

    assert result.allow_create is False
    assert result.missing_fields == (
        "category_id",
        "title",
        "purpose",
        "quantity",
        "unit",
        "unit_price",
        "needed_on",
    )
