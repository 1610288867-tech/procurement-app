"""持久 Agent 任务的状态机与恢复判据（plan3 阶段 3）。"""

from __future__ import annotations

from app.domain.enums import StrEnum


class AgentTaskStatus(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    WAITING_INPUT = "WAITING_INPUT"
    CANCELLING = "CANCELLING"
    CANCELLED = "CANCELLED"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    TIMEOUT = "TIMEOUT"


TASK_QUEUED = AgentTaskStatus.QUEUED.value
TASK_RUNNING = AgentTaskStatus.RUNNING.value
TASK_WAITING_INPUT = AgentTaskStatus.WAITING_INPUT.value
TASK_CANCELLING = AgentTaskStatus.CANCELLING.value
TASK_CANCELLED = AgentTaskStatus.CANCELLED.value
TASK_SUCCEEDED = AgentTaskStatus.SUCCEEDED.value
TASK_FAILED = AgentTaskStatus.FAILED.value
TASK_TIMEOUT = AgentTaskStatus.TIMEOUT.value

TASK_STATUSES = frozenset(status.value for status in AgentTaskStatus)
ACTIVE_TASK_STATUSES = frozenset(
    {TASK_QUEUED, TASK_RUNNING, TASK_WAITING_INPUT, TASK_CANCELLING}
)

MAX_ACTIVE_TASKS_PER_USER = 2
LEASE_SECONDS = 60.0
MAX_ATTEMPTS = 2


def can_cancel(status: str) -> bool:
    return status in {TASK_QUEUED, TASK_RUNNING}


def is_claimable(status: str, *, lease_expired: bool, attempts: int) -> bool:
    if status == TASK_QUEUED:
        return attempts < MAX_ATTEMPTS
    return status == TASK_RUNNING and lease_expired and attempts < MAX_ATTEMPTS


__all__ = [
    "ACTIVE_TASK_STATUSES",
    "LEASE_SECONDS",
    "MAX_ACTIVE_TASKS_PER_USER",
    "MAX_ATTEMPTS",
    "AgentTaskStatus",
    "TASK_STATUSES",
    "can_cancel",
    "is_claimable",
]
