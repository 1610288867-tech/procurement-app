"""阶段 5：申请/审批事件只驱动确定性读模型刷新。"""

from __future__ import annotations

from typing import Final

REFRESH_EVENT_TYPES: Final[frozenset[str]] = frozenset(
    {
        "APPROVAL_STARTED",
        "APPROVAL_APPROVED",
        "APPROVAL_REJECTED",
        "APPROVAL_COMPLETED",
    }
)


def should_refresh_policy_deviation(event_type: str) -> bool:
    """只有会改变计划/实际审批链语义的事件才刷新；认领只是执行细节。"""

    return event_type in REFRESH_EVENT_TYPES


def snapshot_should_replace(*, current_seq: int | None, event_seq: int) -> bool:
    """同一事件重放和过期事件都不覆盖较新的读模型。"""

    return current_seq is None or event_seq > current_seq


__all__ = [
    "REFRESH_EVENT_TYPES",
    "should_refresh_policy_deviation",
    "snapshot_should_replace",
]
