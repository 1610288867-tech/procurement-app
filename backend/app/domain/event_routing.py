"""plan3 阶段 4：白名单事件的确定性投递路由。

事件本体仍是各业务表的权威事实；这里只决定“该不该打扰、打扰谁、用什么
线程键”。路由不调用模型，也不产生业务副作用。
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

AUDIENCE_OWNER = "OWNER"
AUDIENCE_ADMIN = "ADMIN"
AUDIENCE_ACTOR = "ACTOR"
#: 财务受众（2A.7，2026-12-22）：发起终止的通知收件人 ——
#: 确认入口在财务手里，不通知的话挂起的终止只有碰巧打开页面才被看见。
AUDIENCE_FINANCE = "FINANCE"

APPROVAL_COMPLETED = "APPROVAL_COMPLETED"
APPROVAL_REJECTED = "APPROVAL_REJECTED"
INVOICE_MATCH_FAILED = "INVOICE_MATCH_FAILED"
POLICY_DEVIATION_UPDATED = "POLICY_DEVIATION_UPDATED"
TASK_SUCCEEDED = "TASK_SUCCEEDED"
TASK_FAILED = "TASK_FAILED"

REQUEST_TERMINATION_REQUESTED = "REQUEST_TERMINATION_REQUESTED"
REQUEST_TERMINATED = "REQUEST_TERMINATED"

REQUEST_EVENT_TYPES = frozenset(
    {
        APPROVAL_COMPLETED,
        APPROVAL_REJECTED,
        INVOICE_MATCH_FAILED,
        REQUEST_TERMINATION_REQUESTED,
        REQUEST_TERMINATED,
    }
)
TASK_EVENT_TYPES = frozenset({TASK_SUCCEEDED, TASK_FAILED})

#: 审批滞留提醒（审查添加项 8，2026-12-22）。**不是 request_events 上的业务事件**：
#: 它由巡检生成，走 Outbox 直接通知申请人（event_id 用 uuid5 决定性派生，
#: 同一张申请同一窗口天然去重）。不进 REQUEST_EVENT_TYPES 白名单 ——
#: 那份白名单管的是"业务事件顺带通知"，这里是"巡检主动提醒"，两条路不混。
OVERDUE_REMINDER_TYPE = "APPROVAL_OVERDUE"


def deviation_alert_fingerprint(payload: Mapping[str, Any]) -> str:
    """告警内容的**稳定指纹**（2A.9，2026-12-22）：告警集合不变 → 同一指纹。

    偏差投影在**每条**审批事件后刷新；之前通知按"源事件 id"派生，
    同一份告警会随审批链上的后续事件反复重发（管理员被刷屏）。
    改为对 ALERT 行集合（申请 × 条款 × 缺的角色）做内容指纹：
    内容不变 → 同一指纹 → Outbox 的 event_id 去重把重复压成一条；
    出现新缺口 → 指纹变化 → 才会有新通知。
    """
    rows = payload.get("rows") if isinstance(payload, Mapping) else None
    alerts: list[str] = []
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, Mapping) or row.get("level") != "ALERT":
                continue
            missing = row.get("missing")
            if isinstance(missing, (list, tuple)):
                missing_text = ",".join(sorted(str(item) for item in missing))
            else:
                missing_text = str(missing or "")
            alerts.append(
                "|".join(
                    str(row.get(field) or "")
                    for field in ("request_code", "clause_key", "clause_version", "kind")
                )
                + f"|{missing_text}"
            )
    return hashlib.sha256("\n".join(sorted(alerts)).encode("utf-8")).hexdigest()


def deviation_alert_notification_id(fingerprint: str) -> uuid.UUID:
    """同一份告警内容 → 同一个通知 id；Outbox 的 event_id 去重负责"不重发"。"""
    return uuid.uuid5(uuid.NAMESPACE_URL, f"policy-deviation-alert:{fingerprint}")


@dataclass(frozen=True)
class EventRoute:
    """一次白名单事件的投递意图；收件人在基础设施层按受众展开。"""

    event_type: str
    audience: str
    thread_id: uuid.UUID
    title: str
    status: str


def route_overdue_reminder(
    *,
    request_id: uuid.UUID,
    title: str,
    code: str,
    days: int,
) -> EventRoute:
    """审批滞留提醒的投递意图：给申请人（owner），NEEDS_ATTENTION。"""
    return EventRoute(
        event_type=OVERDUE_REMINDER_TYPE,
        audience=AUDIENCE_OWNER,
        thread_id=request_id,
        title=f"「{title or code}」审批已滞留 {days} 天",
        status="NEEDS_ATTENTION",
    )


def route_request_event(
    event_type: str,
    payload: Mapping[str, Any],
    *,
    thread_id: uuid.UUID,
    owner_id: uuid.UUID,
    request_title: str,
    request_code: str,
) -> EventRoute | None:
    """首批业务事件只投递申请所有者；其他事件留在时间线，不生成通知。"""
    if event_type not in REQUEST_EVENT_TYPES:
        return None
    title = f"{request_title or request_code}"
    if event_type == APPROVAL_COMPLETED:
        return EventRoute(
            event_type=event_type,
            audience=AUDIENCE_OWNER,
            thread_id=thread_id,
            title=f"{title} 审批完成",
            status="INFO",
        )
    if event_type == APPROVAL_REJECTED:
        return EventRoute(
            event_type=event_type,
            audience=AUDIENCE_OWNER,
            thread_id=thread_id,
            title=f"{title} 审批驳回",
            status="NEEDS_ATTENTION",
        )
    if event_type == REQUEST_TERMINATION_REQUESTED:
        # 发起终止 → 通知**财务**（2A.7，2026-12-22）：
        # 挂起的终止只有财务能确认，收件人必须是它而不是申请人。
        return EventRoute(
            event_type=event_type,
            audience=AUDIENCE_FINANCE,
            thread_id=thread_id,
            title=f"{title} 发起终止，待财务确认",
            status="NEEDS_ATTENTION",
        )
    if event_type == REQUEST_TERMINATED:
        # 确认终止 → 通知**申请人**：单子没了，申请人要第一个知道。
        return EventRoute(
            event_type=event_type,
            audience=AUDIENCE_OWNER,
            thread_id=thread_id,
            title=f"{title} 已终止",
            status="INFO",
        )
    return EventRoute(
        event_type=event_type,
        audience=AUDIENCE_OWNER,
        thread_id=thread_id,
        title=f"{title} 发票匹配失败",
        status="NEEDS_ATTENTION",
    )


def route_deviation_event(
    payload: Mapping[str, Any],
    *,
    event_id: uuid.UUID,
    event_seq: int,
) -> EventRoute | None:
    """偏差投影只在有人工要看的缺口时打扰管理员；正常刷新不打扰。"""
    metrics = payload.get("metrics")
    alert_count = 0
    if isinstance(metrics, Mapping):
        try:
            alert_count = int(metrics.get("alert_count") or 0)
        except (TypeError, ValueError):
            alert_count = 0
    if alert_count <= 0:
        return None
    return EventRoute(
        event_type=POLICY_DEVIATION_UPDATED,
        audience=AUDIENCE_ADMIN,
        thread_id=event_id,
        title="内控偏差需要人工确认",
        status="NEEDS_ATTENTION",
    )


def route_task_event(
    event_type: str,
    *,
    task_id: uuid.UUID,
    actor_id: uuid.UUID,
    title: str,
) -> EventRoute | None:
    """任务只通知所有者；取消/心跳/恢复属于进度，不主动打扰。"""
    if event_type not in TASK_EVENT_TYPES:
        return None
    return EventRoute(
        event_type=event_type,
        audience=AUDIENCE_ACTOR,
        thread_id=task_id,
        title=title or f"任务 {str(task_id)[:8]}",
        status=event_type.removeprefix("TASK_"),
    )


__all__ = [
    "AUDIENCE_ACTOR",
    "AUDIENCE_ADMIN",
    "AUDIENCE_FINANCE",
    "AUDIENCE_OWNER",
    "EventRoute",
    "INVOICE_MATCH_FAILED",
    "POLICY_DEVIATION_UPDATED",
    "REQUEST_EVENT_TYPES",
    "REQUEST_TERMINATED",
    "REQUEST_TERMINATION_REQUESTED",
    "TASK_EVENT_TYPES",
    "route_deviation_event",
    "route_request_event",
    "route_task_event",
    "deviation_alert_fingerprint",
    "deviation_alert_notification_id",
]
