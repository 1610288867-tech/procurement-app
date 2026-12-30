"""数据级权限的纯函数测试（M3）。

按角色算「可见范围」，是 M4 之后所有查询都要挂在 WHERE 上的那条条件。
这一层是纯 Python：不碰数据库、不碰 HTTP。

验收对应关系（PROGRESS.md M3）：
    REQUESTER 只看自己 / DEPT_MANAGER 看本部门 / PROCUREMENT 跨部门 / ADMIN 全部
"""

import pytest

from app.domain.events import requester_visible_event
from app.domain.permissions import Visibility, resolve_visibility, sees_commercial_details

pytestmark = pytest.mark.unit


def test_requester_only_sees_own_requests() -> None:
    assert resolve_visibility(["REQUESTER"]) is Visibility.SELF


def test_department_manager_sees_own_department() -> None:
    assert resolve_visibility(["DEPT_MANAGER"]) is Visibility.DEPARTMENT


def test_department_head_sees_own_department() -> None:
    assert resolve_visibility(["DEPT_HEAD"]) is Visibility.DEPARTMENT


@pytest.mark.parametrize("role", ["PROCUREMENT", "FINANCE", "RECEIVER", "GM"])
def test_company_wide_roles_see_across_departments(role: str) -> None:
    """这四种角色的职责就是跨部门，看不见别的部门反而干不了活。"""
    assert resolve_visibility([role]) is Visibility.ALL


def test_admin_sees_everything() -> None:
    assert resolve_visibility(["ADMIN"]) is Visibility.ALL


def test_unknown_role_falls_back_to_the_narrowest_scope() -> None:
    """认不出的角色一律按最保守处理 —— 权限兜底方向只能是更小，不能更大。"""
    assert resolve_visibility(["SOME_FUTURE_ROLE"]) is Visibility.SELF


def test_no_roles_is_the_narrowest_scope() -> None:
    assert resolve_visibility([]) is Visibility.SELF


def test_widest_role_wins_when_a_user_holds_several() -> None:
    """ADMIN 兼任 GM、或主管兼任采购时，取更宽的那个，不能被窄的压回去。"""
    assert resolve_visibility(["REQUESTER", "PROCUREMENT"]) is Visibility.ALL
    assert resolve_visibility(["REQUESTER", "DEPT_MANAGER"]) is Visibility.DEPARTMENT


def test_visibility_orders_from_narrow_to_wide() -> None:
    """顺序本身是逻辑的一部分：取最大靠它，别把顺序改反。"""
    assert Visibility.SELF < Visibility.DEPARTMENT < Visibility.ALL


# ============================ 商业敏感细节（口径①，2026-12-21 拍板） ============================


def test_commercial_roles_see_quote_and_budget_details() -> None:
    """采购 / 财务 / GM / 管理员可以看落选报价、定标理由与预算流水。"""
    for role in ("PROCUREMENT", "FINANCE", "GM", "ADMIN"):
        assert sees_commercial_details([role]) is True, role


def test_non_commercial_roles_do_not_see_commercial_details() -> None:
    """申请人 / 部门级审批人 / 收货员看不到比价底牌 —— 他们不需要它。"""
    for role in ("REQUESTER", "DEPT_MANAGER", "DEPT_HEAD", "RECEIVER"):
        assert sees_commercial_details([role]) is False, role


def test_holding_any_commercial_role_is_enough() -> None:
    """兼职（如 REQUESTER 兼 PROCUREMENT）按持有的全部角色判定。"""
    assert sees_commercial_details(["REQUESTER", "PROCUREMENT"]) is True
    assert sees_commercial_details(["DEPT_MANAGER", "FINANCE"]) is True


def test_requester_visible_event_rules() -> None:
    """事件收口（同源唯一实现）：
    各家报价整条剔除；定标保留成交供应商与成交价、剔除理由与各家报价；其余原样。
    """
    # QUOTATION_ADDED：整条不可见
    keep, payload = requester_visible_event(
        "QUOTATION_ADDED", {"supplier_name": "甲", "amount_fen": 100}
    )
    assert keep is False and payload == {}
    # QUOTATION_AWARDED：裁掉 selection_reason / effective_quotes，其余保留
    award_payload = {
        "supplier_name": "甲",
        "deal_unit_price_fen": 2_000,
        "selection_reason": "价格最低且交期可控",
        "effective_quotes": [{"supplier_name": "乙", "amount_fen": 90}],
    }
    keep, payload = requester_visible_event("QUOTATION_AWARDED", award_payload)
    assert keep is True
    assert payload["supplier_name"] == "甲"
    assert payload["deal_unit_price_fen"] == 2_000
    assert "selection_reason" not in payload
    assert "effective_quotes" not in payload
    # 其他事件原样保留（返回拷贝，不共享可变引用）
    keep, payload = requester_visible_event(
        "PAYMENT_COMPLETED", {"amount_fen": 24_000, "released_fen": 0}
    )
    assert keep is True
    assert payload == {"amount_fen": 24_000, "released_fen": 0}
    assert payload is not None


# ============================ 报价附件判据（口径①补漏，2026-12-22） ============================


def test_quotation_attachment_judgment() -> None:
    """报价附件的唯一判据：kind 命中，或被**任一状态**报价行引用。"""
    from app.domain.attachments import is_quotation_attachment

    # kind 直接命中（没有引用数据也拦）
    assert (
        is_quotation_attachment(
            kind="QUOTATION", attachment_id=None, quotation_attachment_ids=()
        )
        is True
    )
    # 非报价用途且无引用 → 可见
    assert (
        is_quotation_attachment(
            kind="OTHER", attachment_id="att-1", quotation_attachment_ids=[]
        )
        is False
    )
    # 被引用即算（id 按 str 归一比较：payload 里是字符串、仓库行里是 UUID）
    assert (
        is_quotation_attachment(
            kind="OTHER", attachment_id="att-1", quotation_attachment_ids=["att-1"]
        )
        is True
    )
    # attachment_id 缺失时不算（不引用任何东西的附件看 kind）
    assert (
        is_quotation_attachment(
            kind="OTHER", attachment_id=None, quotation_attachment_ids=["att-1"]
        )
        is False
    )


def test_requester_attachment_events_hidden_by_quotation_judgment() -> None:
    """附件事件与列表/下载走**同一判据**：报价类附件的事件整条剔除。"""
    # kind=QUOTATION → 隐藏
    keep, _ = requester_visible_event(
        "ATTACHMENT_ADDED", {"kind": "QUOTATION", "attachment_id": "att-1"}
    )
    assert keep is False
    # kind=OTHER 且未被引用 → 原样可见
    keep, _ = requester_visible_event(
        "ATTACHMENT_ADDED", {"kind": "OTHER", "attachment_id": "att-1"}
    )
    assert keep is True
    # kind=OTHER 但被报价行引用 → 隐藏（历史数据可能挂任意用途）
    keep, _ = requester_visible_event(
        "ATTACHMENT_ADDED",
        {"kind": "OTHER", "attachment_id": "referenced"},
        quotation_attachment_ids=["referenced"],
    )
    assert keep is False
    # 删除事件同判据；合同类不受影响
    keep, _ = requester_visible_event(
        "ATTACHMENT_REMOVED", {"kind": "CONTRACT", "attachment_id": "c-1"}
    )
    assert keep is True
    keep, _ = requester_visible_event(
        "ATTACHMENT_REMOVED",
        {"kind": "OTHER", "attachment_id": "referenced"},
        quotation_attachment_ids=["referenced"],
    )
    assert keep is False
