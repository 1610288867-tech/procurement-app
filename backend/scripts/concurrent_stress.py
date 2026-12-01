"""M18.1 并发压测 —— 对真实服务打并发，产出 **QPS / P95 / 错误率** 与两条硬断言。

============================ 这个脚本存在的理由 ============================
M7 那套"预算并发预留"的正确性，此前只被 pytest（进程内、ASGI 传输、无真网络）撞过。
真实 HTTP 服务 + 真并发连接下，守卫是否仍然成立 —— 没有数字就没有证据。
所以这里量三样东西，并把它们**变成退出码**：

    指标   提交 / 撤回 / 同键重放 / 列表读 —— QPS、P50/P95/P99、错误率
    断言① 并发预留**不超预算**（成功数 = 能整除的笔数；reserved ≤ total）
    断言② **无残留锁**（pg_locks 未授予的锁 == 0；prepared 事务 == 0；
          每张成功单恰一条 RESERVE、撤回后恰一条 RELEASE、预留归零）

错误率的口径要单独说清：**409/422 是业务结局，不是错误**（预算不足与版本冲突
正是并发下*应该*发生的事）。只有 5xx 与网络异常算错误。

============================ 为什么刻意不接进回归入口 ============================
回归的纪律是"固定 14 步、毫秒级到分钟级、失败点可见"。本脚本每次跑要建几十个账号、
打几百个并发请求，还会留下短时存在的负载尖峰 —— 放进每次提交的回归里会让"跑回归"
变成一件要挑时间的事。它是**阶段性验收**（M18），和 `m6-页面实测.mjs` 同一类：
单独跑、可复核、数字进结项报告。要复跑：

    cd backend
    .venv\\Scripts\\python.exe scripts\\concurrent_stress.py

前提：后端在 8000 跑着（`\\.\\scripts\\start.ps1`），数据库容器 healthy。

============================ 数据与清理 ============================
全部对象带 M18 标记：账号 `t-m18-*`、部门 `TDEP-M18-*`、品类 `TCAT-M18-*`。
脚本**自带前后清扫**（上一次崩在中途的残骸不能污染这一次的计数）；
这些前缀同时落在 `testdata_cleanup.py --scope all` 的口径里，双保险。
"""

from __future__ import annotations

import contextlib
import math
import sys
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        with contextlib.suppress(OSError, ValueError):
            _stream.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))   # backend/（导入 app.*）
sys.path.insert(0, str(HERE))          # backend/scripts（复用 regression_probes 的装配）

import httpx  # noqa: E402
import regression_probes as probes  # noqa: E402  （导入无副作用，见其 __main__ 守卫）

BASE = probes.BASE  # http://127.0.0.1:8000
PASSWORD = probes.PASSWORD

#: 并发参数。单位都是"分"。
#:
#: 并发数为什么只有 8：**开发环境的池上限就是 8~10 的并发写**（M17.2 钉死
#: `pool_size=5 + max_overflow=5`，而一次提交要占两条连接：请求会话 + 幂等占位的独立会话）。
#: 实测 20 并发提交会把池排到 30 秒 `pool_timeout` 之外、成批变成 503
#: `DATABASE_UNAVAILABLE` —— 那是**容量边界**（已在结项报告记录），不是守卫缺陷；
#: 用 20 并发去断言"恰好 12 笔成功"只会测到排队本身。断言用的并发数取 8：
#: 仍然超过预算能容的 4 笔，守卫照撞、竞态照造，而排队时间不影响判定。
N_REQUESTERS = 8            # 申请人数量（与提交数一致：每人一张草稿）
N_SUBMIT = 8                # 抢预算的提交数
SUBMIT_AMOUNT_FEN = 80_000  # 800 元/笔
FIT = 4  # 期望成功数 = 预算能整除的笔数
BUDGET_FEN = FIT * SUBMIT_AMOUNT_FEN + 40_000  # 恰好再多出下面那笔边界单的额度
#: 每请求的客户端超时。要**大于**最坏排队时间：这里量的是吞吐，
#: 客户端提前放弃只会让"服务端最终成功"变成假错误（实测 20s 全灭就是这个原因）。
REQUEST_TIMEOUT_SECONDS = 60.0

#: 同键重放用的小额草稿：A 轮结束后预算**恰好**剩这么多。
#: 它故意"卡在边界上" —— 幂等一旦失守，这里立刻超预算。
REPLAY_AMOUNT_FEN = BUDGET_FEN - FIT * SUBMIT_AMOUNT_FEN  # 40_000
N_REPLAY = 6              # 同一个键并发打 6 次
N_READ_WORKERS = 30       # 读风暴并发数
N_READ_ROUNDS = 4         # × 4 轮 = 120 次列表读

STAMP_TAG = "M18"

results: list[tuple[bool, str, str]] = []


def check(ok: bool, title: str, evidence: str = "") -> None:
    results.append((ok, title, evidence))
    print(f"{'✓' if ok else '✗'} {title}" + (f"  —— {evidence}" if evidence else ""))


def _client() -> httpx.Client:
    return httpx.Client(base_url=BASE, timeout=REQUEST_TIMEOUT_SECONDS)


def _login(username: str) -> httpx.Client:
    """登录到 8000（探针口令走 `probes.PASSWORD`）。

    不直接用 `probes.login`：它的客户端超时是 20 秒，而压测的排队时间会超过它 ——
    客户端先放弃、服务端最终成功，指标就会把"其实做成了"记成错误。
    """
    session = _client()
    response = session.post(
        "/api/v1/auth/login", json={"username": username, "password": probes.PASSWORD}
    )
    if response.status_code != 200:
        raise SystemExit(f"登录失败 {username}: {response.status_code} {response.text}")
    return session


# ================================================================ 指标收集


class Metrics:
    """按端点归类每次计时请求：(业务是否按预期, 毫秒, 状态)。"""

    def __init__(self) -> None:
        self._rows: dict[str, list[tuple[bool, float, object]]] = {}
        self._lock = threading.Lock()

    def add(self, endpoint: str, *, ok: bool, ms: float, status: object) -> None:
        with self._lock:
            self._rows.setdefault(endpoint, []).append((ok, ms, status))

    def summary(self) -> list[tuple[str, int, float, float, float, float, float]]:
        """(端点, 次数, QPS(完成数/窗口总时长不做——见下), P50, P95, P99, 错误率)。

        QPS 用**该端点自己的总耗时窗口**算：并发场景下"墙钟时间"才是吞吐的分母，
        用单请求时长平均会得出虚高的数字。
        """
        out = []
        for endpoint, rows in self._rows.items():
            lat = sorted(ms for _, ms, _ in rows)
            errors = sum(1 for ok, _, _ in rows if not ok)
            total_ms = sum(lat)
            # 单端点没有跨请求的墙钟（并发由 barrier 制造）——用"总耗时/次数"的
            # 近似没有意义；QPS 在调用处按轮次的墙钟统一算（见 timed_window）。
            p50 = _percentile(lat, 50)
            p95 = _percentile(lat, 95)
            p99 = _percentile(lat, 99)
            out.append((endpoint, len(rows), total_ms / 1000.0, p50, p95, p99, errors))
        return out


def _percentile(sorted_values: Sequence[float], p: float) -> float:
    if not sorted_values:
        return 0.0
    idx = max(0, math.ceil(p / 100.0 * len(sorted_values)) - 1)
    return float(sorted_values[idx])


#: 每轮的墙钟窗口（秒）→ 该轮 QPS = 完成数 / 窗口
windows: dict[str, float] = {}
metrics = Metrics()


def _barriered(n: int, work: Callable[[int], None]) -> float:
    """n 个线程在栅栏后同时起跑 `work(i)`，返回整轮墙钟秒。

    为什么用 barrier 而不是"开火即各跑各的"：10 个客户端各自建请求的耗时会把
    6 个提交天然错开，**测不到同一瞬间抢同一行预算** —— 那恰恰是 M7 的守卫
    要防的窗口。栅栏把起跑对齐，把竞态制造出来。
    """
    barrier = threading.Barrier(n)
    errors: list[BaseException] = []

    def runner(i: int) -> None:
        try:
            barrier.wait(timeout=30)
            work(i)
        except BaseException as exc:  # noqa: BLE001 - 线程内异常必须带回主线程
            errors.append(exc)

    started = time.perf_counter()
    threads = [threading.Thread(target=runner, args=(i,), daemon=True) for i in range(n)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    if errors:
        raise errors[0]
    return time.perf_counter() - started


def _timed(endpoint: str, fn: Callable[[], httpx.Response], *, ok_when: Callable[[int], bool]) -> int:
    """跑一次并计时。`ok_when(status)` 为假算"错误"（只有 5xx/异常算）。"""
    started = time.perf_counter()
    try:
        response = fn()
        ms = (time.perf_counter() - started) * 1000.0
        metrics.add(endpoint, ok=ok_when(response.status_code), ms=ms, status=response.status_code)
        return int(response.status_code)
    except httpx.HTTPError as exc:
        ms = (time.perf_counter() - started) * 1000.0
        metrics.add(endpoint, ok=False, ms=ms, status=type(exc).__name__)
        return -1


# ================================================================ 数据准备/清理


def _m18_category_ids() -> list[Any]:
    from sqlalchemy import select  # noqa: PLC0415

    from app.database import SessionFactory  # noqa: PLC0415
    from app.infrastructure.records.catalog import PurchaseCategoryRecord  # noqa: PLC0415

    async def run() -> list[Any]:
        async with SessionFactory() as session:
            return list(
                (
                    await session.scalars(
                        select(PurchaseCategoryRecord.id).where(
                            PurchaseCategoryRecord.code.like(f"TCAT-{STAMP_TAG}-%")
                        )
                    )
                ).all()
            )

    return probes._run_db(run)  # noqa: SLF001


def _sweep_leftovers() -> None:
    """开局清扫上一轮（可能崩在中途）的 M18 数据。幂等，先于一切建数据动作。

    删除顺序按外键来（与 `testdata_cleanup.py` 同一套纪律）：
    任务/流水/明细 → 申请 → 预算 → 品类/部门 → 账号的角色挂载与幂等记录 → 账号。
    """
    from sqlalchemy import delete, select  # noqa: PLC0415

    from app.database import SessionFactory  # noqa: PLC0415
    from app.infrastructure.records.approval import (  # noqa: PLC0415
        ApprovalFlowRecord,
        ApprovalTaskRecord,
    )
    from app.infrastructure.records.auth import UserRecord, UserRoleRecord  # noqa: PLC0415
    from app.infrastructure.records.catalog import (  # noqa: PLC0415
        BudgetRecord,
        BudgetTransactionRecord,
        DepartmentRecord,
        PurchaseCategoryRecord,
    )
    from app.infrastructure.records.purchase import (  # noqa: PLC0415
        IdempotencyRecord,
        PurchaseItemRecord,
        PurchaseRequestRecord,
        RequestEventRecord,
    )

    category_ids = _m18_category_ids()
    # 即使没有品类也继续：部门/账号按前缀删，上一轮可能崩在"建品类之前"

    async def run() -> None:
        doomed = select(PurchaseRequestRecord.id).where(
            PurchaseRequestRecord.category_id.in_(category_ids)
        )
        async with SessionFactory() as session:
            for model in (
                ApprovalTaskRecord,
                ApprovalFlowRecord,
                RequestEventRecord,
                BudgetTransactionRecord,
                PurchaseItemRecord,
            ):
                await session.execute(delete(model).where(model.request_id.in_(doomed)))
            await session.execute(delete(PurchaseRequestRecord).where(
                PurchaseRequestRecord.category_id.in_(category_ids)
            ))
            await session.execute(delete(BudgetRecord).where(
                BudgetRecord.category_id.in_(category_ids)
            ))
            await session.execute(delete(PurchaseCategoryRecord).where(
                PurchaseCategoryRecord.id.in_(category_ids)
            ))
            user_ids = select(UserRecord.id).where(
                UserRecord.username.like(f"t-{STAMP_TAG.lower()}-%")
            )
            await session.execute(
                delete(UserRoleRecord).where(UserRoleRecord.user_id.in_(user_ids))
            )
            await session.execute(
                delete(IdempotencyRecord).where(
                    IdempotencyRecord.actor_id.in_(
                        select(UserRecord.id).where(
                            UserRecord.username.like(f"t-{STAMP_TAG.lower()}-%")
                        )
                    )
                )
            )
            await session.execute(
                delete(UserRecord).where(UserRecord.username.like(f"t-{STAMP_TAG.lower()}-%"))
            )
            # 部门必须在**账号与申请之后**删：`users.department_id` 与
            # `purchase_requests.department_id` 都 RESTRICT 引用它（实测踩过：
            # 先删部门 → 外键违约，报错方向指不到"是删除顺序"）。
            await session.execute(delete(DepartmentRecord).where(
                DepartmentRecord.code.like(f"TDEP-{STAMP_TAG}-%")
            ))
            await session.commit()

    probes._run_db(run)  # noqa: SLF001


def _budget_row(department_id: str, category_id: str) -> tuple[int, int, int]:
    from sqlalchemy import select  # noqa: PLC0415

    from app.database import SessionFactory  # noqa: PLC0415
    from app.infrastructure.records.catalog import BudgetRecord  # noqa: PLC0415

    async def run() -> tuple[int, int, int]:
        async with SessionFactory() as session:
            row = (
                await session.execute(
                    select(
                        BudgetRecord.amount_total,
                        BudgetRecord.amount_reserved,
                        BudgetRecord.amount_spent,
                    ).where(
                        BudgetRecord.department_id == uuid.UUID(department_id),
                        BudgetRecord.category_id == uuid.UUID(category_id),
                    )
                )
            ).one_or_none()
        if row is None:
            raise SystemExit("找不到本轮预算行 —— 前置步骤没成功")
        return int(row[0]), int(row[1]), int(row[2])

    return probes._run_db(run)  # noqa: SLF001


def _ledger_map(request_ids: list[str]) -> dict[str, dict[str, int]]:
    """每笔申请的预算流水 {request_id: {kind: 条数}}。"""
    from sqlalchemy import func, select  # noqa: PLC0415

    from app.database import SessionFactory  # noqa: PLC0415
    from app.infrastructure.records.catalog import BudgetTransactionRecord  # noqa: PLC0415

    if not request_ids:
        return {}
    ids = [uuid.UUID(value) for value in request_ids]

    async def run() -> dict[str, dict[str, int]]:
        async with SessionFactory() as session:
            rows = (
                await session.execute(
                    select(
                        BudgetTransactionRecord.request_id,
                        BudgetTransactionRecord.kind,
                        func.count(),
                    )
                    .where(BudgetTransactionRecord.request_id.in_(ids))
                    .group_by(BudgetTransactionRecord.request_id, BudgetTransactionRecord.kind)
                )
            ).all()
        out: dict[str, dict[str, int]] = {}
        for request_id, kind, count in rows:
            out.setdefault(str(request_id), {})[str(kind)] = int(count)
        return out

    return probes._run_db(run)  # noqa: SLF001


def _flow_task_map(request_ids: list[str]) -> dict[str, int]:
    """每笔申请的审批任务数（经由 flow）。"""
    from app.database import SessionFactory  # noqa: PLC0415

    if not request_ids:
        return {}
    ids = [uuid.UUID(value) for value in request_ids]

    async def run() -> dict[str, int]:
        from sqlalchemy import func, select  # noqa: PLC0415

        from app.infrastructure.records.approval import (  # noqa: PLC0415
            ApprovalFlowRecord,
            ApprovalTaskRecord,
        )

        async with SessionFactory() as session:
            flows = (
                await session.execute(
                    select(
                        ApprovalFlowRecord.request_id,
                        func.count(ApprovalTaskRecord.id),
                    )
                    .outerjoin(
                        ApprovalTaskRecord, ApprovalTaskRecord.flow_id == ApprovalFlowRecord.id
                    )
                    .where(ApprovalFlowRecord.request_id.in_(ids))
                    .group_by(ApprovalFlowRecord.request_id)
                )
            ).all()
        return {str(request_id): int(count) for request_id, count in flows}

    return probes._run_db(run)  # noqa: SLF001


def _lock_residuals() -> tuple[int, int]:
    """(未授予锁数, prepared 事务数) —— 只统计本库。"""
    from sqlalchemy import text  # noqa: PLC0415

    from app.database import SessionFactory  # noqa: PLC0415

    async def run() -> tuple[int, int]:
        async with SessionFactory() as session:
            ungranted = (
                await session.execute(
                    text(
                        "select count(*) from pg_locks l join pg_database d on d.oid = l.database "
                        "where not l.granted and d.datname = current_database()"
                    )
                )
            ).scalar_one()
            prepared = (
                await session.execute(text("select count(*) from pg_prepared_xacts"))
            ).scalar_one()
        return int(ungranted), int(prepared)

    return probes._run_db(run)  # noqa: SLF001


def _residual_users() -> int:
    from sqlalchemy import func, select  # noqa: PLC0415

    from app.database import SessionFactory  # noqa: PLC0415
    from app.infrastructure.records.auth import UserRecord  # noqa: PLC0415

    async def run() -> int:
        async with SessionFactory() as session:
            return int(
                (
                    await session.scalar(
                        select(func.count())
                        .select_from(UserRecord)
                        .where(UserRecord.username.like(f"t-{STAMP_TAG.lower()}-%"))
                    )
                )
                or 0
            )

    return probes._run_db(run)  # noqa: SLF001


# ================================================================ 主流程


def main() -> int:
    print("=" * 72)
    print("M18.1 并发压测：抢预算（写）+ 撤回释放 + 同键重放幂等 + 并发读风暴")
    print("=" * 72)

    try:
        if httpx.get(f"{BASE}/health/live", timeout=5).status_code != 200:
            raise SystemExit(f"后端没在 {BASE} 上。先跑：.\\scripts\\start.ps1")
    except httpx.HTTPError as exc:
        raise SystemExit(f"后端没在 {BASE} 上（{exc}）。先跑：.\\scripts\\start.ps1") from exc

    stamp = uuid.uuid4().hex[:6].upper()
    # admin 是种子账号（口令在 ADMIN 元组里），而 `probes.login` 用的是探针账号口令，
    # 所以这里手动登一次 —— 与 regression_probes.main 的做法一致。
    admin = probes.client()
    login = admin.post(
        "/api/v1/auth/login",
        json={"username": probes.ADMIN[0], "password": probes.ADMIN[1]},
    )
    if login.status_code != 200:
        raise SystemExit(f"管理员登录失败：{login.status_code} {login.text}")

    _sweep_leftovers()

    department = admin.post(
        "/api/v1/admin/departments",
        json={"name": "压测部", "code": f"TDEP-{STAMP_TAG}-{stamp}"},
    ).json()
    category = admin.post(
        "/api/v1/admin/categories",
        json={
            "name": "压测品类",
            "code": f"TCAT-{STAMP_TAG}-{stamp}",
            "approval_policy": probes.ONE_STEP_POLICY,
        },
    ).json()
    dept_id, cat_id = department["id"], category["id"]
    budget = admin.post(
        "/api/v1/admin/budgets",
        json={
            "department_id": dept_id,
            "category_id": cat_id,
            "year": datetime.now(UTC).year,
            "amount_fen": BUDGET_FEN,
        },
    )
    if budget.status_code != 201:
        raise SystemExit(f"建预算失败：{budget.status_code} {budget.text}")
    probes.make_user(f"t-m18-mgr-{stamp}", ["DEPT_MANAGER"], dept_id)

    requesters = [
        _login(probes.make_user(f"t-m18-req-{i}-{stamp}", ["REQUESTER"], dept_id))
        for i in range(N_REQUESTERS)
    ]

    # ---- 草稿（不计时；计时只覆盖被测端点）----
    drafts: list[tuple[int, str, int]] = []  # (requester_idx, request_id, version)
    for index in range(N_SUBMIT):
        owner = index % N_REQUESTERS
        created = requesters[owner].post(
            "/api/v1/requests",
            json={"category_id": cat_id, "title": f"M18 并发压测-{index}"},
        )
        body = created.json()
        items = requesters[owner].put(
            f"/api/v1/requests/{body['id']}/items",
            json={
                "version": body["version"],
                "items": [
                    {
                        "name": "压测物资",
                        "quantity": 1,
                        "unit": "件",
                        "unit_price_fen": SUBMIT_AMOUNT_FEN,
                    }
                ],
            },
        )
        drafts.append((owner, body["id"], items.json()["version"]))

    # 同键重放用的边界草稿（金额恰好等于 A 轮后的剩余）
    replay_owner = 0
    replay_created = requesters[replay_owner].post(
        "/api/v1/requests",
        json={"category_id": cat_id, "title": "M18 同键重放边界单"},
    ).json()
    replay_items = requesters[replay_owner].put(
        f"/api/v1/requests/{replay_created['id']}/items",
        json={
            "version": replay_created["version"],
            "items": [
                {
                    "name": "压测物资",
                    "quantity": 1,
                    "unit": "件",
                    "unit_price_fen": REPLAY_AMOUNT_FEN,
                }
            ],
        },
    ).json()
    replay_id = replay_created["id"]
    replay_version = replay_items["version"]
    replay_key = uuid.uuid4().hex

    statuses: dict[str, list[int]] = {}

    def record(name: str, code: int) -> None:
        statuses.setdefault(name, []).append(code)

    # ---------------- 轮 A：N_SUBMIT 个提交抢一份预算 ----------------
    #: 并发线程的完成顺序是乱的，所以状态必须**按下标**存 ——
    #: 用 `statuses['submit']` 的顺序去 zip(drafts) 会把"A 的结果"记到"B 的草稿"上。
    submit_codes: list[int] = [0] * N_SUBMIT

    def submit_work(i: int) -> None:
        owner, request_id, version = drafts[i]
        code = _timed(
            "POST /requests/{id}/submit（并发抢预算）",
            lambda: requesters[owner].post(
                f"/api/v1/requests/{request_id}/submit",
                json={"version": version},
                headers={"Idempotency-Key": uuid.uuid4().hex},
            ),
            # 422 = 预算不足，是**预期内的守卫在工作**；5xx 才是错误
            ok_when=lambda s: s in (200, 409, 422),
        )
        submit_codes[i] = code
        record("submit", code)

    windows["A 提交"] = _barriered(N_SUBMIT, submit_work)
    ok_count = submit_codes.count(200)
    insufficient = submit_codes.count(422)
    server_errors = sum(1 for c in submit_codes if c >= 500 or c == -1)
    check(
        ok_count == FIT and insufficient == N_SUBMIT - FIT and server_errors == 0,
        f"断言① 并发预留不超预算：{FIT} 笔成功、{N_SUBMIT - FIT} 笔被预算守卫拒绝、0 个 5xx",
        f"200={ok_count} 422={insufficient} 其他={sorted(set(submit_codes) - {200, 422})}",
    )

    approved = [
        (owner, request_id)
        for (owner, request_id, _v), code in zip(drafts, submit_codes, strict=True)
        if code == 200
    ]
    request_ids = [request_id for _, request_id in approved] + [replay_id]

    total, reserved, spent = _budget_row(dept_id, cat_id)
    check(
        reserved == ok_count * SUBMIT_AMOUNT_FEN and reserved <= total and spent == 0,
        "断言①续：库里的预留 = 成功笔数 × 单笔金额，且不超过总额",
        f"total={total} reserved={reserved} spent={spent}",
    )

    ledgers = _ledger_map(request_ids)
    double_reserve = {
        request_id: kinds.get("RESERVE", 0)
        for request_id, kinds in ledgers.items()
        if kinds.get("RESERVE", 0) != 1
    }
    check(
        not double_reserve,
        "断言②：每张成功申请**恰好一条** RESERVE（并发/重试没有重复预留）",
        f"异常单：{list(double_reserve.items())[:3]}" if double_reserve else f"{len(request_ids)} 张核对",
    )

    flows = _flow_task_map([rid for _, rid in approved])
    check(
        all(count >= 1 for count in flows.values()) and len(flows) == len(approved),
        "断言②续：成功提交没有半截审批链（有流、有任务）",
        f"{len(flows)}/{len(approved)}",
    )

    # ---------------- 轮 C：同一幂等键并发重放（先于撤回，占用剩余边界额）----------------
    def replay_work(_i: int) -> None:
        code = _timed(
            "POST /requests/{id}/submit（同键 ×6 并发）",
            lambda: requesters[replay_owner].post(
                f"/api/v1/requests/{replay_id}/submit",
                json={"version": replay_version},
                headers={"Idempotency-Key": replay_key},
            ),
            ok_when=lambda s: s in (200, 409),
        )
        record("replay", code)

    windows["C 同键重放"] = _barriered(N_REPLAY, replay_work)
    replay_ok = statuses["replay"].count(200)
    replay_5xx = sum(1 for c in statuses["replay"] if c >= 500 or c == -1)
    replay_ledger = ledgers.get(replay_id) or _ledger_map([replay_id]).get(replay_id, {})
    check(
        replay_ok >= 1 and replay_5xx == 0 and replay_ledger.get("RESERVE", 0) == 1,
        "断言②续：同键并发重放 6 次，**只执行一次**（恰好一条 RESERVE、边界余额没有被超），"
        "其余按预期重放或被拒",
        f"200={replay_ok} 409={statuses['replay'].count(409)} RESERVE 条数={replay_ledger.get('RESERVE', 0)}",
    )

    # 重放单也进 B 轮撤回集合（owner/version 现读，避免依赖哪次响应的 version）
    detail = requesters[replay_owner].get(f"/api/v1/requests/{replay_id}").json()["request"]
    withdraws: list[tuple[int, str, int]] = []
    for owner, request_id in approved:
        d = requesters[owner].get(f"/api/v1/requests/{request_id}").json()["request"]
        withdraws.append((owner, request_id, d["version"]))
    withdraws.append((replay_owner, replay_id, detail["version"]))

    # ---------------- 轮 B：并发撤回，把预留全部放回 ----------------
    def withdraw_work(i: int) -> None:
        owner, request_id, version = withdraws[i]
        code = _timed(
            "POST /requests/{id}/withdraw（并发释放）",
            lambda: requesters[owner].post(
                f"/api/v1/requests/{request_id}/withdraw",
                json={"version": version},
                headers={"Idempotency-Key": uuid.uuid4().hex},
            ),
            ok_when=lambda s: s in (200, 409),
        )
        record("withdraw", code)

    windows["B 撤回"] = _barriered(len(withdraws), withdraw_work)
    withdrawn_ok = statuses["withdraw"].count(200)
    _t2, reserved_after, spent_after = _budget_row(dept_id, cat_id)
    ledgers_after = _ledger_map(request_ids)
    release_missing = [
        rid
        for rid in request_ids
        if (ledgers_after.get(rid) or {}).get("RELEASE", 0) != 1
    ]
    check(
        withdrawn_ok == len(withdraws) and reserved_after == 0 and spent_after == 0
        and not release_missing,
        "断言②续：并发撤回后预留**归零**、每笔恰一条 RELEASE（差额显式释放，无漏无重）",
        f"成功撤回 {withdrawn_ok}/{len(withdraws)} reserved={reserved_after} 缺 RELEASE={release_missing[:3]}",
    )

    # ---------------- 轮 R：并发读风暴（列表接口）----------------
    def read_work(i: int) -> None:
        _timed(
            "GET /requests（并发读）",
            lambda: requesters[i % N_REQUESTERS].get(
                "/api/v1/requests", params={"limit": 20}
            ),
            ok_when=lambda s: s == 200,
        )

    read_started = time.perf_counter()
    for _round in range(N_READ_ROUNDS):
        _barriered(N_READ_WORKERS, read_work)
    windows["R 读"] = time.perf_counter() - read_started

    # ---------------- 残留锁检查 ----------------
    ungranted, prepared = _lock_residuals()
    check(
        ungranted == 0 and prepared == 0,
        "断言②续：无残留锁（未授予锁 == 0、prepared 事务 == 0）",
        f"ungranted={ungranted} prepared={prepared}",
    )

    # ---------------- 错误率汇总 ----------------
    all_rows = [row for rows in metrics._rows.values() for row in rows]  # noqa: SLF001 - 汇总视图
    errors = sum(1 for ok, _, _ in all_rows if not ok)
    check(
        errors == 0,
        f"全程 {len(all_rows)} 个计时请求，错误率 = {errors / max(1, len(all_rows)):.1%}（只有 5xx/网络异常算错误）",
        f"错误 {errors} 个" if errors else "0",
    )

    # ---------------- 指标表 ----------------
    print()
    print(f"{'端点':<40} {'次数':>5} {'P50ms':>8} {'P95ms':>8} {'P99ms':>8} {'QPS':>10}")
    print("-" * 88)
    for endpoint, count, _total_s, p50, p95, p99, err in metrics.summary():
        window = _window_for(endpoint)
        qps = count / window if window > 0 else float("nan")
        flag = f"  ← {err} 个错误" if err else ""
        print(
            f"{endpoint:<40} {count:>5} {p50:>8.1f} {p95:>8.1f} {p99:>8.1f} {qps:>10.1f}{flag}"
        )
    print()
    print(
        "轮次墙钟：A 提交 {:.2f}s ｜ C 同键 {:.2f}s ｜ B 撤回 {:.2f}s ｜ R 读 {:.2f}s".format(
            windows.get("A 提交", 0),
            windows.get("C 同键重放", 0),
            windows.get("B 撤回", 0),
            windows.get("R 读", 0),
        )
    )
    print("QPS 口径：该端点完成数 ÷ 对应轮次的墙钟窗口（并发由栅栏对齐起跑制造）。")

    failed = [title for ok, title, _ in results if not ok]
    print()
    print(f"共 {len(results)} 项检查，失败 {len(failed)} 项")
    for title in failed:
        print("  ✗ " + title)
    return 0 if not failed else 1


def _window_for(endpoint: str) -> float:
    if "submit（并发抢预算" in endpoint:
        return windows.get("A 提交", 0.0)
    if "同键" in endpoint:
        return windows.get("C 同键重放", 0.0)
    if "withdraw" in endpoint:
        return windows.get("B 撤回", 0.0)
    if "读" in endpoint:
        return windows.get("R 读", 0.0)
    return 0.0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        # 无论成败都清扫本轮数据 —— 压测残骸不该靠人工收尾
        with contextlib.suppress(BaseException):  # noqa: BLE001 - 清扫失败不该盖住主退出码
            _sweep_leftovers()
            print(f"清理完成（残留压测账号 {_residual_users()}）")
    sys.exit(code)
