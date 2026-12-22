"""主单状态迁移表（M5）。

这一层是纯 Python，**不 import 任何框架**。

============================ 只写当前阶段用得到的转移 ============================
M5 只做"草稿到提交"这半段，所以 `TRANSITIONS` 里**只有四个状态**：

    DRAFT ──> IN_APPROVAL ──> WITHDRAWN
      └────> DISCARDED

不要一次把 12 个状态全写完。两个理由，第二个更重要：

1. 一次写完，测试会非常难写；
2. **写完却没有任何触发路径的状态，会让状态机测试失去意义** ——
   你测的那个转移根本走不到，测试全绿也只是"没测到"。
   M6 加 `SOURCING` / `REJECTED`，M9 加履约链那几个，都是**用到时才加**。

============================ 为什么要有 can_transition ============================
迁移表本身只是数据；真正会出事的写法是各处自己 `if status == "DRAFT"`。
只留一个判定入口，加新状态时改这里一处，漏不掉。
"""

from __future__ import annotations

from app.domain.enums import RequestStatus

# 值用集合：判断"能不能去"是 O(1)，而且写出来的形状一眼能看出全貌。
TRANSITIONS: dict[RequestStatus, frozenset[RequestStatus]] = {
    RequestStatus.DRAFT: frozenset(
        {RequestStatus.IN_APPROVAL, RequestStatus.DISCARDED}
    ),
    # M6：审批的两个出口 —— 全通过进 SOURCING，任一级驳回进 REJECTED
    RequestStatus.IN_APPROVAL: frozenset(
        {RequestStatus.WITHDRAWN, RequestStatus.SOURCING, RequestStatus.REJECTED}
    ),
    RequestStatus.DISCARDED: frozenset(),
    RequestStatus.WITHDRAWN: frozenset(),
    # M10 / 8.1：定标成功进 AWARDED。8.2：定标之后下单、收货。
    # 口径⑤（2026-12-21）：SOURCING / AWARDED 可终止（TERMINATED，终态）——
    # 审批通过后没有任何出口、预算预留永久占用是审查点名的 P1；ORDERED 已对
    # 供应商发出订单，涉及对外义务，**不在**首批终止范围（拍板意见）。
    RequestStatus.SOURCING: frozenset({RequestStatus.AWARDED, RequestStatus.TERMINATED}),
    RequestStatus.REJECTED: frozenset(),
    RequestStatus.AWARDED: frozenset({RequestStatus.ORDERED, RequestStatus.TERMINATED}),
    # ⚠️ **没有 PARTIALLY_RECEIVED**：第一版只做整单收货，
    # 而"收了一部分"由订单/收货表的明细表达，主单**不动**
    # （没收齐就一直停在 ORDERED）—— 留一个走不到的状态，
    # 只会让"合法/非法转移"那批测试失去意义。
    RequestStatus.ORDERED: frozenset({RequestStatus.RECEIVED}),
    # M10 / 8.3：登记发票之后进 INVOICED（等待付款）。
    RequestStatus.RECEIVED: frozenset({RequestStatus.INVOICED}),
    # M10 / 8.4：执行付款 → PAID；归档 → CLOSED（终态）。
    RequestStatus.INVOICED: frozenset({RequestStatus.PAID}),
    # INVOICED 是错票纠错链的回退边（换票重走收票→付款）：链路绕开
    # can_transition 直接走仓储条件更新，但权威表必须与实现一致。
    RequestStatus.PAID: frozenset({RequestStatus.INVOICED, RequestStatus.CLOSED}),
    RequestStatus.CLOSED: frozenset(),
    # 口径⑤：终止是终态（采购发起、财务确认后才进入）。
    RequestStatus.TERMINATED: frozenset(),
}


def can_transition(current: str, target: str) -> bool:
    """`current` 能不能走到 `target`。

    认不出的状态一律返回 False（**兜底只能往"不允许"的方向兜**）：
    库里万一有一条来路不明的状态，它不该换来任何可执行的转移。
    """
    try:
        source = RequestStatus(current)
        destination = RequestStatus(target)
    except ValueError:
        return False
    return destination in TRANSITIONS.get(source, frozenset())


def allowed_targets(current: str) -> frozenset[RequestStatus]:
    """当前状态可以往哪走。给测试与报错信息用。"""
    try:
        return TRANSITIONS.get(RequestStatus(current), frozenset())
    except ValueError:
        return frozenset()
