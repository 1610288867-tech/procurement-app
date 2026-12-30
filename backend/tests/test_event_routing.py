"""plan3 阶段 4：白名单事件路由与低打扰通知的领域契约。"""

from __future__ import annotations

import uuid

import pytest

from app.domain.event_routing import (
    AUDIENCE_ACTOR,
    AUDIENCE_ADMIN,
    AUDIENCE_OWNER,
    deviation_alert_fingerprint,
    deviation_alert_notification_id,
    route_deviation_event,
    route_request_event,
    route_task_event,
)
from app.domain.events import EVENT_TYPES, INVOICE_MATCH_FAILED


@pytest.mark.unit
def test_only_whitelisted_business_events_are_routed() -> None:
    thread_id = uuid.uuid4()
    owner_id = uuid.uuid4()

    approved = route_request_event(
        "APPROVAL_COMPLETED",
        {},
        thread_id=thread_id,
        owner_id=owner_id,
        request_title="采购测试电脑",
        request_code="PR-2026-A1B2C3",
    )
    rejected = route_request_event(
        "APPROVAL_REJECTED",
        {"comment": "预算不够"},
        thread_id=thread_id,
        owner_id=owner_id,
        request_title="采购测试电脑",
        request_code="PR-2026-A1B2C3",
    )
    match_failed = route_request_event(
        "INVOICE_MATCH_FAILED",
        {"issues": [{"code": "AMOUNT_MISMATCH"}]},
        thread_id=thread_id,
        owner_id=owner_id,
        request_title="采购测试电脑",
        request_code="PR-2026-A1B2C3",
    )

    assert approved is not None
    assert approved.audience == AUDIENCE_OWNER
    assert approved.status == "INFO"
    assert approved.title == "采购测试电脑 审批完成"
    assert rejected is not None
    assert rejected.audience == AUDIENCE_OWNER
    assert rejected.status == "NEEDS_ATTENTION"
    assert rejected.title == "采购测试电脑 审批驳回"
    assert match_failed is not None
    assert match_failed.audience == AUDIENCE_OWNER
    assert match_failed.status == "NEEDS_ATTENTION"
    assert match_failed.title == "采购测试电脑 发票匹配失败"


@pytest.mark.unit
def test_request_events_outside_the_first_batch_are_ignored() -> None:
    assert (
        route_request_event(
            "APPROVAL_CLAIMED",
            {},
            thread_id=uuid.uuid4(),
            owner_id=uuid.uuid4(),
            request_title="不应该投递",
            request_code="PR-2026-X",
        )
        is None
    )


@pytest.mark.unit
def test_invoice_match_failure_is_an_event_whitelist_member() -> None:
    assert INVOICE_MATCH_FAILED in EVENT_TYPES


@pytest.mark.unit
def test_deviation_updates_notify_admins_only_when_actionable() -> None:
    event_id = uuid.uuid4()
    actionable = route_deviation_event(
        {
            "metrics": {"alert_count": 1, "info_count": 1},
            "findings": [{"request_code": "PR-2026-A1B2C3", "level": "ALERT"}],
        },
        event_id=event_id,
        event_seq=42,
    )
    quiet = route_deviation_event(
        {"metrics": {"alert_count": 0, "info_count": 0}, "findings": []},
        event_id=uuid.uuid4(),
        event_seq=43,
    )

    assert actionable is not None
    assert actionable.audience == AUDIENCE_ADMIN
    assert actionable.thread_id == event_id
    assert actionable.status == "NEEDS_ATTENTION"
    assert actionable.title == "内控偏差需要人工确认"
    assert quiet is None


@pytest.mark.unit
def test_deviation_notification_id_is_stable_per_alert_content() -> None:
    """2A.9（2026-12-22）：通知 id 按**告警内容**派生 —— 内容不变不重发。

    之前按源事件 id 派生：审批链上每个后续事件都带着"仍有告警"的快照
    再发一条同文通知（刷屏）。现在同一告警集合 → 同一 id → Outbox 去重。
    """
    alert_payload = {
        "rows": [
            {
                "request_code": "REQ-1",
                "clause_key": "dual-approve",
                "clause_version": 2,
                "kind": "MISSING",
                "level": "ALERT",
                "missing": ["FINANCE", "PROCUREMENT"],
            },
            {
                "request_code": "REQ-2",
                "clause_key": "dual-approve",
                "clause_version": 1,
                "kind": "MISSING",
                "level": "ALERT",
                "missing": ["GM"],
            },
        ]
    }
    fingerprint = deviation_alert_fingerprint(alert_payload)
    first = deviation_alert_notification_id(fingerprint)
    second = deviation_alert_notification_id(
        deviation_alert_fingerprint(alert_payload)
    )
    assert first == second, "同一告警集合必须得到同一个通知 id"

    changed = deviation_alert_fingerprint(
        {
            "rows": [
                {
                    "request_code": "REQ-3",
                    "clause_key": "dual-approve",
                    "clause_version": 2,
                    "kind": "MISSING",
                    "level": "ALERT",
                    "missing": ["FINANCE"],
                }
            ]
        }
    )
    assert changed != fingerprint, "新缺口出现必须换指纹（才会产生新通知）"

    quiet = deviation_alert_fingerprint({"rows": []})
    assert deviation_alert_notification_id(quiet) == deviation_alert_notification_id(
        deviation_alert_fingerprint({"rows": []})
    ), "无告警时指纹同样稳定"


@pytest.mark.unit
def test_task_notifications_only_reach_the_task_owner() -> None:
    task_id = uuid.uuid4()
    actor_id = uuid.uuid4()

    succeeded = route_task_event(
        "TASK_SUCCEEDED",
        task_id=task_id,
        actor_id=actor_id,
        title="汇总最近申请",
    )
    failed = route_task_event(
        "TASK_FAILED",
        task_id=task_id,
        actor_id=actor_id,
        title="汇总最近申请",
    )

    assert succeeded is not None
    assert succeeded.audience == AUDIENCE_ACTOR
    assert succeeded.thread_id == task_id
    assert succeeded.status == "SUCCEEDED"
    assert succeeded.title == "汇总最近申请"
    assert failed is not None
    assert failed.status == "FAILED"
    assert failed.title == "汇总最近申请"
