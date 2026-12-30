"""批次 A1：端到端演示数据（`DEMO-` 前缀，可清理）。

用法（**在 backend 目录下**）：

    python -m scripts.seed_demo            # 第一次建；已有 DEMO- 数据则跳过
    python -m scripts.seed_demo --reset    # 先清掉 DEMO- 数据，再重建
    python -m scripts.seed_demo --purge    # 只清理

============================ 为什么不直接往表里塞行 ============================
演示数据最容易犯的错是"行都在、状态不对"：预算预留没加、审批流指针停在 1、
订单金额与发票对不上。这种数据在页面上看起来像真的，一操作就 409/422。
所以这里**走真实 HTTP 接口**（ASGITransport，不需要起 uvicorn）：
建草稿 → 提交 → 审批 → 询价 → 下单 → 收货 → 收票 → 付款 → 归档，
每一步都由业务用例校验，状态、预算、事件、审批链自己长出来。

============================ 数据边界 ============================
所有数据都挂在 `DEMO-DEPT` / `DEMO-CAT` / `DEMO-SUP-*` / `demo-*` 账号下，
申请标题统一 `DEMO-` 前缀。清理只按这些标识删，不碰种子数据、评测 `EVAL-` 数据。
演示账号口令与 `scripts/seed.py` 相同：`Dev-Passw0rd!`（仅本地合成数据）。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sys
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import delete, or_, select

from app.database import SessionFactory
from app.infrastructure.records.approval import ApprovalTaskRecord
from app.infrastructure.records.audit import AuditLogRecord
from app.infrastructure.records.auth import UserRecord
from app.infrastructure.records.catalog import (
    BudgetRecord,
    BudgetTransactionRecord,
    DepartmentRecord,
    PurchaseCategoryRecord,
    SupplierRecord,
)
from app.infrastructure.records.fulfillment import PurchaseOrderRecord
from app.infrastructure.records.invoice import InvoiceRecord
from app.infrastructure.records.purchase import (
    PurchaseRequestRecord,
    RequestEventRecord,
)
from app.infrastructure.records.sourcing import QuotationRecord
from app.main import app
from scripts.cleanup_shared import (
    delete_request_rows,
    delete_request_scoped_rows,
    delete_user_scoped_rows,
)
from scripts.seed import DEMO_PASSWORD, seed

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        with contextlib.suppress(OSError, ValueError):
            _stream.reconfigure(encoding="utf-8", errors="replace")

# 种子脚本不是排障现场：只留警告，避免把 12 条业务链的访问日志全打出来。
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("procurement").setLevel(logging.WARNING)

BASE_URL = "http://demo.local"
DEPARTMENT_CODE = "DEMO-DEPT"
DEPARTMENT_NAME = "演示部门"
CATEGORY_CODE = "DEMO-CAT"
CATEGORY_NAME = "演示品类"
SUPPLIER_CODES = ("DEMO-SUP-001", "DEMO-SUP-002", "DEMO-SUP-003")
DEMO_USERS = (
    ("demo-requester", "演示申请人", "REQUESTER"),
    ("demo-manager", "演示主管", "DEPT_MANAGER"),
    ("demo-head", "演示负责人", "DEPT_HEAD"),
    ("demo-receiver", "演示收货人", "RECEIVER"),
)
BUDGET_FEN = 100_000_000  # 100 万元
REQUEST_FEN = 250_000  # 2,500 元：命中主管 + 负责人两级
POLICY = {
    "steps": [
        {"order": 10, "role": "DEPT_MANAGER", "mode": "SINGLE", "when": {"gte": ["amount_fen", 0]}},
        {"order": 20, "role": "DEPT_HEAD", "mode": "SINGLE", "when": {"gte": ["amount_fen", 100_000]}},
    ],
    "skip_when_framework_contract": False,
}


def _key() -> str:
    return uuid.uuid4().hex


def _ok(response: httpx.Response, *expected: int) -> dict[str, Any]:
    if response.status_code not in expected:
        raise RuntimeError(
            f"{response.request.method} {response.request.url} -> "
            f"{response.status_code}: {response.text[:800]}"
        )
    body = response.json()
    if not isinstance(body, dict):
        raise RuntimeError(f"期望 JSON 对象，实际 {type(body).__name__}")
    return body


async def _login(client: httpx.AsyncClient, username: str) -> None:
    response = await client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": DEMO_PASSWORD},
    )
    _ok(response, 200)


async def _client(username: str) -> httpx.AsyncClient:
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=BASE_URL,
        timeout=60.0,
    )
    await _login(client, username)
    return client


async def _find(path: str, client: httpx.AsyncClient, **params: Any) -> list[dict[str, Any]]:
    response = await client.get(path, params=params)
    body = response.json()
    return body if isinstance(body, list) else body.get("items", [])


async def _ensure_department(admin: httpx.AsyncClient) -> dict[str, Any]:
    rows = await _find("/api/v1/departments", admin)
    for row in rows:
        if row.get("code") == DEPARTMENT_CODE:
            return row
    return _ok(
        await admin.post(
            "/api/v1/admin/departments",
            json={"name": DEPARTMENT_NAME, "code": DEPARTMENT_CODE},
        ),
        201,
    )


async def _ensure_category(admin: httpx.AsyncClient) -> dict[str, Any]:
    rows = await _find("/api/v1/admin/categories", admin)
    for row in rows:
        if row.get("code") == CATEGORY_CODE:
            return row
    return _ok(
        await admin.post(
            "/api/v1/admin/categories",
            json={
                "name": CATEGORY_NAME,
                "code": CATEGORY_CODE,
                "form_schema": {"type": "object", "properties": {}},
                "approval_policy": POLICY,
            },
        ),
        201,
    )


async def _ensure_budget(
    admin: httpx.AsyncClient, *, department_id: str, category_id: str, year: int
) -> dict[str, Any]:
    rows = await _find(
        "/api/v1/admin/budgets",
        admin,
        department_id=department_id,
        year=year,
    )
    for row in rows:
        if row.get("category_id") == category_id:
            return row
    return _ok(
        await admin.post(
            "/api/v1/admin/budgets",
            json={
                "department_id": department_id,
                "category_id": category_id,
                "year": year,
                "amount_fen": BUDGET_FEN,
            },
        ),
        201,
    )


async def _ensure_suppliers(admin: httpx.AsyncClient) -> list[dict[str, Any]]:
    existing = {row.get("code"): row for row in await _find("/api/v1/admin/suppliers", admin)}
    expiry = (datetime.now(UTC) + timedelta(days=365)).isoformat()
    result: list[dict[str, Any]] = []
    for index, code in enumerate(SUPPLIER_CODES, start=1):
        row = existing.get(code)
        if row is None:
            row = _ok(
                await admin.post(
                    "/api/v1/admin/suppliers",
                    json={
                        "name": f"演示供应商 {index}",
                        "code": code,
                        "qualification_expires_at": expiry,
                    },
                ),
                201,
            )
        result.append(row)
    return result


async def _ensure_users(admin: httpx.AsyncClient, *, department_id: str) -> None:
    async with SessionFactory() as session:
        existing = set(
            (
                await session.scalars(
                    select(UserRecord.username).where(
                        UserRecord.username.in_([item[0] for item in DEMO_USERS])
                    )
                )
            ).all()
        )
    for username, full_name, role in DEMO_USERS:
        if username in existing:
            continue
        _ok(
            await admin.post(
                "/api/v1/admin/users",
                json={
                    "username": username,
                    "password": DEMO_PASSWORD,
                    "full_name": full_name,
                    "roles": [role],
                    "department_id": department_id,
                },
            ),
            201,
        )


async def _todo_task(client: httpx.AsyncClient, request_id: str) -> dict[str, Any]:
    body = _ok(await client.get("/api/v1/approvals/tasks", params={"limit": 100}), 200)
    for item in body.get("items", []):
        if item["request"]["id"] == request_id:
            return item["task"]
    raise RuntimeError(f"待办里找不到申请 {request_id}")


async def _request_detail(client: httpx.AsyncClient, request_id: str) -> dict[str, Any]:
    body = _ok(await client.get(f"/api/v1/requests/{request_id}"), 200)
    return body["request"]


async def _create_draft(
    requester: httpx.AsyncClient,
    *,
    category_id: str,
    title: str,
    amount_fen: int,
    urgency: str = "NORMAL",
) -> dict[str, Any]:
    draft = _ok(
        await requester.post(
            "/api/v1/requests",
            json={
                "category_id": category_id,
                "title": title,
                "reason": "演示数据（批次 A1）",
                "urgency": urgency,
            },
        ),
        201,
    )
    return _ok(
        await requester.put(
            f"/api/v1/requests/{draft['id']}/items",
            json={
                "version": draft["version"],
                "items": [
                    {
                        "name": f"{title} 明细",
                        "spec": "演示规格",
                        "quantity": 1,
                        "unit": "件",
                        "unit_price_fen": amount_fen,
                    }
                ],
            },
        ),
        200,
    )


async def _submit(requester: httpx.AsyncClient, request_id: str, version: int) -> dict[str, Any]:
    return _ok(
        await requester.post(
            f"/api/v1/requests/{request_id}/submit",
            json={"version": version},
            headers={"Idempotency-Key": _key()},
        ),
        200,
    )


async def _approve(client: httpx.AsyncClient, request_id: str, *, comment: str) -> dict[str, Any]:
    task = await _todo_task(client, request_id)
    return _ok(
        await client.post(
            f"/api/v1/approvals/tasks/{task['id']}/approve",
            json={"version": task["version"], "comment": comment},
        ),
        200,
    )


async def _reject(client: httpx.AsyncClient, request_id: str, *, comment: str) -> dict[str, Any]:
    task = await _todo_task(client, request_id)
    return _ok(
        await client.post(
            f"/api/v1/approvals/tasks/{task['id']}/reject",
            json={"version": task["version"], "comment": comment},
        ),
        200,
    )


async def _add_quotes(
    procurement: httpx.AsyncClient,
    *,
    request_id: str,
    suppliers: list[dict[str, Any]],
    base_fen: int,
) -> None:
    for index, supplier in enumerate(suppliers):
        _ok(
            await procurement.post(
                f"/api/v1/requests/{request_id}/quotations",
                json={
                    "supplier_id": supplier["id"],
                    "amount_fen": base_fen - 20_000 + index * 10_000,
                },
            ),
            201,
        )


async def _award_and_order(
    procurement: httpx.AsyncClient,
    *,
    request_id: str,
    supplier_id: str,
) -> dict[str, Any]:
    current = await _request_detail(procurement, request_id)
    awarded = _ok(
        await procurement.post(
            f"/api/v1/requests/{request_id}/award",
            json={"supplier_id": supplier_id, "version": current["version"]},
            headers={"Idempotency-Key": _key()},
        ),
        200,
    )
    request = awarded["request"]
    return _ok(
        await procurement.post(
            f"/api/v1/requests/{request_id}/orders",
            json={"version": request["version"]},
            headers={"Idempotency-Key": _key()},
        ),
        201,
    )


async def _receive(
    receiver: httpx.AsyncClient, *, request_id: str, order: dict[str, Any]
) -> dict[str, Any]:
    lines = order["lines"]
    accepted = {line["id"]: line["quantity"] for line in lines}
    return _ok(
        await receiver.post(
            f"/api/v1/requests/{request_id}/receipts",
            json={
                "accepted": accepted,
                "note": "演示收货（全部合格）",
                "version": order["order"]["request_version"],
            },
            headers={"Idempotency-Key": _key()},
        ),
        201,
    )


async def _invoice(
    finance: httpx.AsyncClient,
    *,
    request_id: str,
    order: dict[str, Any],
    invoice_no: str,
) -> dict[str, Any]:
    return _ok(
        await finance.post(
            f"/api/v1/requests/{request_id}/invoices",
            json={
                "supplier_id": order["supplier_id"],
                "invoice_no": invoice_no,
                "amount_fen": order["amount_fen"],
                "tax_amount_fen": 0,
                "issued_on": datetime.now(UTC).date().isoformat(),
                "version": order["request_version"],
            },
            headers={"Idempotency-Key": _key()},
        ),
        201,
    )


async def _pay(finance: httpx.AsyncClient, *, request_id: str) -> dict[str, Any]:
    created = _ok(
        await finance.post(
            f"/api/v1/requests/{request_id}/payments",
            headers={"Idempotency-Key": _key()},
        ),
        201,
    )
    return _ok(
        await finance.post(
            f"/api/v1/payments/{created['payment']['id']}/pay",
            json={"version": created["request_version"]},
            headers={"Idempotency-Key": _key()},
        ),
        200,
    )


async def _scenario(
    *,
    title: str,
    target: str,
    requester: httpx.AsyncClient,
    manager: httpx.AsyncClient,
    head: httpx.AsyncClient,
    procurement: httpx.AsyncClient,
    receiver: httpx.AsyncClient,
    finance: httpx.AsyncClient,
    category_id: str,
    suppliers: list[dict[str, Any]],
    amount_fen: int = REQUEST_FEN,
    urgency: str = "NORMAL",
) -> dict[str, Any]:
    draft = await _create_draft(
        requester,
        category_id=category_id,
        title=title,
        amount_fen=amount_fen,
        urgency=urgency,
    )
    if target == "DRAFT":
        return draft

    submitted = await _submit(requester, draft["id"], draft["version"])
    if target == "IN_APPROVAL_L1":
        return submitted
    if target == "REJECTED":
        await _reject(manager, draft["id"], comment="演示：预算说明不完整，请补充后再提。")
        return await _request_detail(requester, draft["id"])
    if target == "WITHDRAWN":
        _ok(
            await requester.post(
                f"/api/v1/requests/{draft['id']}/withdraw",
                json={"version": submitted["version"]},
                headers={"Idempotency-Key": _key()},
            ),
            200,
        )
        return await _request_detail(requester, draft["id"])

    await _approve(manager, draft["id"], comment="演示：主管同意。")
    if target == "IN_APPROVAL_L2":
        return await _request_detail(requester, draft["id"])

    await _approve(head, draft["id"], comment="演示：负责人同意。")
    await _add_quotes(
        procurement,
        request_id=draft["id"],
        suppliers=suppliers,
        base_fen=amount_fen,
    )
    if target == "SOURCING":
        return await _request_detail(requester, draft["id"])

    order = await _award_and_order(
        procurement,
        request_id=draft["id"],
        supplier_id=suppliers[0]["id"],
    )
    if target == "ORDERED":
        return await _request_detail(requester, draft["id"])

    receipt = await _receive(receiver, request_id=draft["id"], order=order)
    if target == "RECEIVED":
        return await _request_detail(requester, draft["id"])

    await _invoice(
        finance,
        request_id=draft["id"],
        order=receipt["order"],
        invoice_no=f"DEMO-INV-{draft['code']}",
    )
    if target == "INVOICED":
        return await _request_detail(requester, draft["id"])

    paid = await _pay(finance, request_id=draft["id"])
    if target == "PAID":
        return await _request_detail(requester, draft["id"])

    if target == "REFUNDED":
        payment = paid["payment"]
        _ok(
            await finance.post(
                f"/api/v1/payments/{payment['id']}/refunds",
                json={"amount_fen": payment["amount_fen"], "reason": "演示：全额退款"},
                headers={"Idempotency-Key": _key()},
            ),
            201,
        )
        return await _request_detail(requester, draft["id"])

    # CLOSED
    current = await _request_detail(requester, draft["id"])
    _ok(
        await finance.post(
            f"/api/v1/requests/{draft['id']}/close",
            json={"version": current["version"]},
        ),
        200,
    )
    return await _request_detail(requester, draft["id"])


async def purge_demo() -> None:
    """只删 DEMO- 前缀的数据。顺序按外键依赖从叶子到根。

    申请从属行与账号引用行（Outbox / 投递 / Agent 任务 / 聊天等）走
    `scripts/cleanup_shared.py` 的共享顺序 —— 演示数据走真实 HTTP，
    会像真实用户一样长出通知（`event_outbox.owner_id` 对 users 是
    RESTRICT）；不删它们，走完付款流程的演示单在删账号那一步必炸
    （2026-12-22 审查 P1-8）。
    """
    async with SessionFactory() as session:
        demo_users = list(
            (
                await session.scalars(
                    select(UserRecord.id).where(UserRecord.username.like("demo-%"))
                )
            ).all()
        )
        demo_department = (
            await session.scalars(
                select(DepartmentRecord).where(DepartmentRecord.code == DEPARTMENT_CODE)
            )
        ).one_or_none()
        demo_category = (
            await session.scalars(
                select(PurchaseCategoryRecord).where(
                    PurchaseCategoryRecord.code == CATEGORY_CODE
                )
            )
        ).one_or_none()
        demo_suppliers = list(
            (
                await session.scalars(
                    select(SupplierRecord).where(SupplierRecord.code.in_(SUPPLIER_CODES))
                )
            ).all()
        )
        demo_requests = list(
            (
                await session.scalars(
                    select(PurchaseRequestRecord).where(
                        PurchaseRequestRecord.title.like("DEMO-%")
                    )
                )
            ).all()
        )
        demo_budgets = []
        if demo_department is not None or demo_category is not None:
            filters = []
            if demo_department is not None:
                filters.append(BudgetRecord.department_id == demo_department.id)
            if demo_category is not None:
                filters.append(BudgetRecord.category_id == demo_category.id)
            demo_budgets = list(
                (await session.scalars(select(BudgetRecord).where(or_(*filters)))).all()
            )
        request_ids = [row.id for row in demo_requests]
        budget_ids = [row.id for row in demo_budgets]
        supplier_ids = [row.id for row in demo_suppliers]

        # ① 申请及其从属（通知按 thread_id 一并清），再删申请主行
        if request_ids:
            await delete_request_scoped_rows(session, request_ids=request_ids)
            await delete_request_rows(session, request_ids=request_ids)

        # ② 账号：只删**没有被幸存数据引用**的 demo 用户。
        # 演示账号可能在手工/验收流程里当过审批人、报价登记人（历史实测就有）——
        # 幸存的申请行以 RESTRICT 指着他们，硬删会撞外键。跳过并报告是
        # "不误删非 DEMO 数据"的正确形状：那几张账号还是别人的流程证据。
        deletable_users = [
            user_id
            for user_id in demo_users
            if not await _user_still_referenced(session, user_id)
        ]
        skipped_users = len(demo_users) - len(deletable_users)
        if deletable_users:
            await delete_user_scoped_rows(session, user_ids=deletable_users)
        if skipped_users:
            print(
                f"  保留 {skipped_users} 个 demo 账号：仍被幸存申请"
                "（审批决定/指派、事件、报价登记人）引用，不属于 DEMO 数据的删得掉部分。"
            )

        # ③ 演示主数据（预算/品类/部门/供应商）：还**被非 DEMO 申请引用**时整体保留。
        # 预算流水（budget_id RESTRICT）、申请的部门/品类外键、报价/订单/发票的
        # 供应商外键都会挡删除 —— 硬删就是外键炸；跳过则 purge 永远可重跑、可幂等。
        blocked: list[str] = []
        if demo_department is not None:
            outside = (
                await session.scalars(
                    select(PurchaseRequestRecord.id).where(
                        PurchaseRequestRecord.department_id == demo_department.id,
                        PurchaseRequestRecord.title.notlike("DEMO-%"),
                    )
                )
            ).all()
            if outside:
                blocked.append(f"部门仍被 {len(outside)} 张非 DEMO 申请引用")
        if demo_category is not None:
            outside = (
                await session.scalars(
                    select(PurchaseRequestRecord.id).where(
                        PurchaseRequestRecord.category_id == demo_category.id,
                        PurchaseRequestRecord.title.notlike("DEMO-%"),
                    )
                )
            ).all()
            if outside:
                blocked.append(f"品类仍被 {len(outside)} 张非 DEMO 申请引用")
        if budget_ids:
            tx = (
                await session.scalars(
                    select(BudgetTransactionRecord.id).where(
                        BudgetTransactionRecord.budget_id.in_(budget_ids)
                    )
                )
            ).all()
            if tx:
                blocked.append(f"演示预算仍有 {len(tx)} 条流水（来自非 DEMO 申请）")
        if supplier_ids:
            quoted = (
                await session.scalars(
                    select(QuotationRecord.id).where(
                        QuotationRecord.supplier_id.in_(supplier_ids)
                    )
                )
            ).all()
            ordered = (
                await session.scalars(
                    select(PurchaseOrderRecord.id).where(
                        PurchaseOrderRecord.supplier_id.in_(supplier_ids)
                    )
                )
            ).all()
            invoiced = (
                await session.scalars(
                    select(InvoiceRecord.id).where(
                        InvoiceRecord.supplier_id.in_(supplier_ids)
                    )
                )
            ).all()
            if quoted or ordered or invoiced:
                blocked.append(
                    "演示供应商仍被幸存报价/订单/发票引用"
                    f"（{len(quoted)}/{len(ordered)}/{len(invoiced)}）"
                )
        if blocked:
            print("  保留演示主数据（预算/品类/部门/供应商）：" + "；".join(blocked))
            target_ids = [str(row.id) for row in demo_requests]
            target_ids += [str(row) for row in deletable_users]
        else:
            # ④ 预算（流水已随申请 CASCADE 清掉）→ 品类 → 部门 → 供应商
            if demo_department is not None or demo_category is not None:
                filters = []
                if demo_department is not None:
                    filters.append(BudgetRecord.department_id == demo_department.id)
                if demo_category is not None:
                    filters.append(BudgetRecord.category_id == demo_category.id)
                await session.execute(delete(BudgetRecord).where(or_(*filters)))
            if demo_category is not None:
                await session.execute(
                    delete(PurchaseCategoryRecord).where(
                        PurchaseCategoryRecord.id == demo_category.id
                    )
                )
            if demo_department is not None:
                await session.execute(
                    delete(DepartmentRecord).where(
                        DepartmentRecord.id == demo_department.id
                    )
                )
            if supplier_ids:
                await session.execute(
                    delete(SupplierRecord).where(SupplierRecord.id.in_(supplier_ids))
                )
            target_ids = [str(row.id) for row in demo_requests]
            target_ids += [str(row) for row in deletable_users]
            target_ids += [str(row.id) for row in demo_suppliers]
            target_ids += [str(row.id) for row in demo_budgets]
            if demo_department is not None:
                target_ids.append(str(demo_department.id))
            if demo_category is not None:
                target_ids.append(str(demo_category.id))
        if target_ids:
            await session.execute(
                delete(AuditLogRecord).where(AuditLogRecord.target_id.in_(target_ids))
            )
        await session.commit()


async def _user_still_referenced(session: Any, user_id: uuid.UUID) -> bool:
    """demo 用户是否还被**幸存**的申请流程数据引用（RESTRICT 外键指向它）。"""
    decided = await session.scalar(
        select(ApprovalTaskRecord.id).where(
            ApprovalTaskRecord.decided_by == user_id
        ).limit(1)
    )
    if decided is not None:
        return True
    assigned = await session.scalar(
        select(ApprovalTaskRecord.id).where(
            ApprovalTaskRecord.assignee_id == user_id
        ).limit(1)
    )
    if assigned is not None:
        return True
    acted = await session.scalar(
        select(RequestEventRecord.id).where(
            RequestEventRecord.actor_id == user_id
        ).limit(1)
    )
    if acted is not None:
        return True
    quoted = await session.scalar(
        select(QuotationRecord.id).where(
            QuotationRecord.created_by == user_id
        ).limit(1)
    )
    return quoted is not None


async def _counts() -> dict[str, int]:
    async with SessionFactory() as session:
        requests = len(
            (
                await session.scalars(
                    select(PurchaseRequestRecord.id).where(
                        PurchaseRequestRecord.title.like("DEMO-%")
                    )
                )
            ).all()
        )
        return {"demo_requests": requests}


async def seed_demo(*, reset: bool = False) -> None:
    await seed()
    existing = await _counts()
    if existing["demo_requests"]:
        if not reset:
            print(
                f"已有 {existing['demo_requests']} 条 DEMO- 申请；"
                "如需重建请加 --reset（只删 DEMO- 数据）。"
            )
            return
        await purge_demo()

    year = datetime.now(UTC).year
    admin = await _client("admin")
    try:
        department = await _ensure_department(admin)
        category = await _ensure_category(admin)
        await _ensure_budget(
            admin,
            department_id=department["id"],
            category_id=category["id"],
            year=year,
        )
        suppliers = await _ensure_suppliers(admin)
        await _ensure_users(admin, department_id=department["id"])
    finally:
        await admin.aclose()

    clients = {}
    try:
        for username in ("demo-requester", "demo-manager", "demo-head", "procurement", "demo-receiver", "finance"):
            clients[username] = await _client(username)
        requester = clients["demo-requester"]
        manager = clients["demo-manager"]
        head = clients["demo-head"]
        procurement = clients["procurement"]
        receiver = clients["demo-receiver"]
        finance = clients["finance"]

        scenarios = [
            ("DEMO-01 草稿", "DRAFT", REQUEST_FEN, "NORMAL"),
            ("DEMO-02 审批中-第1级", "IN_APPROVAL_L1", REQUEST_FEN, "NORMAL"),
            ("DEMO-03 审批中-第2级", "IN_APPROVAL_L2", REQUEST_FEN, "NORMAL"),
            ("DEMO-04 已驳回（加急）", "REJECTED", REQUEST_FEN, "URGENT"),
            ("DEMO-05 已撤回", "WITHDRAWN", REQUEST_FEN, "NORMAL"),
            ("DEMO-06 询价中", "SOURCING", REQUEST_FEN, "NORMAL"),
            ("DEMO-07 已下单", "ORDERED", REQUEST_FEN, "NORMAL"),
            ("DEMO-08 已收货", "RECEIVED", REQUEST_FEN, "NORMAL"),
            ("DEMO-09 已收票", "INVOICED", REQUEST_FEN, "NORMAL"),
            ("DEMO-10 已付款", "PAID", REQUEST_FEN, "NORMAL"),
            ("DEMO-11 已归档", "CLOSED", REQUEST_FEN, "NORMAL"),
            ("DEMO-12 已退款", "REFUNDED", REQUEST_FEN, "NORMAL"),
        ]
        for title, target, amount, urgency in scenarios:
            result = await _scenario(
                title=title,
                target=target,
                requester=requester,
                manager=manager,
                head=head,
                procurement=procurement,
                receiver=receiver,
                finance=finance,
                category_id=category["id"],
                suppliers=suppliers,
                amount_fen=amount,
                urgency=urgency,
            )
            print(f"  ✓ {title:<24} {result.get('status'):<14} {result.get('code')}")
    finally:
        for client in clients.values():
            await client.aclose()

    print(f"完成：{await _counts()}")


async def main() -> int:
    if "--purge" in sys.argv:
        await purge_demo()
        print("已清理 DEMO- 前缀的演示数据。")
        return 0
    await seed_demo(reset="--reset" in sys.argv)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
