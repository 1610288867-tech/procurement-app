"""Fulfillment / Settlement 响应词表契约测试（批次 3）。

这里钉住的是 **字段值域**，不钉实现类：Pydantic 字段可以由 StrEnum 或
Literal 供给，只要 OpenAPI 生成的可选值与数据库 CHECK 和既有 API 一致。
"""

from __future__ import annotations

from enum import StrEnum
from types import UnionType
from typing import Literal, Union, get_args, get_origin

import pytest
from pydantic import BaseModel

from app.boundaries.http import (
    agent_runs,
    auth,
    fulfillment,
    knowledge,
    policy,
    settlement,
    sourcing,
)

pytestmark = pytest.mark.unit

def _allowed_values(annotation: object) -> frozenset[str]:
    """从 Literal / StrEnum 注解提取响应值；裸 str 返回空集合。"""
    if get_origin(annotation) is list:
        return frozenset().union(*( _allowed_values(arg) for arg in get_args(annotation)))
    if get_origin(annotation) in (Union, UnionType):
        args = [arg for arg in get_args(annotation) if arg is not type(None)]
        if len(args) == 1:
            return _allowed_values(args[0])
    if get_origin(annotation) is Literal:
        return frozenset(str(value) for value in get_args(annotation))
    if isinstance(annotation, type) and issubclass(annotation, StrEnum):
        return frozenset(member.value for member in annotation)
    return frozenset()


REQUEST_STATUSES = frozenset(
    {
        "DRAFT",
        "IN_APPROVAL",
        "DISCARDED",
        "WITHDRAWN",
        "SOURCING",
        "REJECTED",
        "AWARDED",
        "ORDERED",
        "RECEIVED",
        "INVOICED",
        "PAID",
        "CLOSED",
        # 口径⑤（2026-12-21）：终止终态（`RequestStatus.TERMINATED` 有真实入口
        # `confirm_termination`）—— 词表契约跟着数据库 CHECK 与枚举一起扩。
        "TERMINATED",
    }
)
ORDER_STATUSES = frozenset({"ORDERED", "RECEIVED"})
RECEIPT_STATUSES = frozenset({"RECEIVED"})
INVOICE_STATUSES = frozenset({"ACTIVE", "VOIDED"})
PAYMENT_STATUSES = frozenset({"PENDING", "PAID", "FAILED", "REFUNDED"})
MATCH_ISSUE_CODES = frozenset(
    {
        "OVER_RECEIPT",
        "AMOUNT_MISMATCH",
        "SUPPLIER_MISMATCH",
        "NO_ORDER",
        "NO_RECEIPT",
        "NO_INVOICE",
    }
)
QUOTATION_STATUSES = frozenset(
    {
        "SUBMITTED",
        "EXPIRED",
        "SELECTED",
        "NOT_SELECTED",
        # 更正报价（审查添加项 5，2026-12-22）：被顶替的历史行
        "SUPERSEDED",
    }
)
POLICY_COVERAGE_STATUSES = frozenset({"IMPLEMENTED", "UNVERIFIABLE", "GAP"})
POLICY_DEVIATION_KINDS = frozenset({"MISSING", "EXTRA"})
POLICY_DEVIATION_LEVELS = frozenset({"ALERT", "INFO"})
AGENT_RUN_STATUSES = frozenset({"RUNNING", "FINISHED", "INTERRUPTED", "FAILED"})
KNOWLEDGE_DOC_STATUSES = frozenset({"PENDING", "READY", "FAILED"})
AUTH_ROLES = frozenset(
    {
        "REQUESTER",
        "DEPT_MANAGER",
        "DEPT_HEAD",
        "PROCUREMENT",
        "FINANCE",
        "GM",
        "RECEIVER",
        "ADMIN",
    }
)
CHAT_MESSAGE_ROLES = frozenset({"USER", "ASSISTANT"})
AGENT_STOP_REASONS = frozenset(
    {
        "answered",
        "max_rounds",
        "timeout",
        "too_many_failures",
        "fell_back_to_policy",
        "fell_back_to_policy_empty",
    }
)


@pytest.mark.parametrize(
    ("model", "field", "expected_values"),
    [
        (fulfillment.RequestSummaryOut, "status", REQUEST_STATUSES),
        (fulfillment.OrderOut, "status", ORDER_STATUSES),
        (fulfillment.OrderOut, "request_status", REQUEST_STATUSES),
        (fulfillment.ReceiptOut, "status", RECEIPT_STATUSES),
        (settlement.RequestSummaryOut, "status", REQUEST_STATUSES),
        (settlement.InvoiceAddedOut, "request_status", REQUEST_STATUSES),
        (settlement.InvoiceVoidedOut, "request_status", REQUEST_STATUSES),
        (settlement.InvoiceOut, "status", INVOICE_STATUSES),
        (settlement.MatchRequestOut, "status", REQUEST_STATUSES),
        (settlement.MatchIssueOut, "code", MATCH_ISSUE_CODES),
        (settlement.PaymentCreatedOut, "request_status", REQUEST_STATUSES),
        (settlement.PaymentOut, "status", PAYMENT_STATUSES),
        (settlement.PayOut, "request_status", REQUEST_STATUSES),
        (settlement.RefundOut, "request_status", REQUEST_STATUSES),
        (settlement.CloseOut, "status", REQUEST_STATUSES),
        (sourcing.RequestSummaryOut, "status", REQUEST_STATUSES),
        (sourcing.QuotationOut, "status", QUOTATION_STATUSES),
        (policy.CoverageRowOut, "status", POLICY_COVERAGE_STATUSES),
        (policy.DeviationRowOut, "kind", POLICY_DEVIATION_KINDS),
        (policy.DeviationRowOut, "level", POLICY_DEVIATION_LEVELS),
        (agent_runs.AgentRunOut, "status", AGENT_RUN_STATUSES),
        (knowledge.DocOut, "status", KNOWLEDGE_DOC_STATUSES),
        (auth.UserOut, "roles", AUTH_ROLES),
        (knowledge.MessageOut, "role", CHAT_MESSAGE_ROLES),
        (knowledge.AskOut, "agent_stop_reason", AGENT_STOP_REASONS),
        (knowledge.ConfirmDraftOut, "status", REQUEST_STATUSES & {"DRAFT"}),
    ],
)
def test_response_wordlist_matches_the_database_and_api(
    model: type[BaseModel], field: str, expected_values: frozenset[str]
) -> None:
    annotation = model.model_fields[field].annotation
    assert _allowed_values(annotation) == expected_values, (
        f"{model.__name__}.{field} 必须有封闭值域"
    )
