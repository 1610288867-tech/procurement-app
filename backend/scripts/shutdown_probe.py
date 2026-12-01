"""M17.1 优雅停机探针：真的杀掉一个进程，看它有没有半截事务。

============================ 为什么不能只写单测 ============================
单测里可以断言"排水计数归零"，但它答不了验收项真正问的那件事：
**进程收到终止信号的那一刻，正在写库的请求会不会被砍断。**

所以这个脚本：
1. 起一个**独立的** uvicorn（端口 8021，不碰正在跑的 8000）；
2. 让 6 个线程同时提交申请（每次提交是一整个事务：主单状态 + 审批链 + 预留）；
3. 在提交进行到一半时发 `CTRL_BREAK_EVENT`（uvicorn 在 Windows 上监听的就是它，
   等价于 Linux 的 SIGTERM）；
4. 进程退出后回查数据库：**状态不是草稿的单，必须有审批链**；
   有审批链必须有任务 —— 这几种"半截"才是最危险的状态。

============================ 关于"至少有一个请求跨过了信号" ============================
如果信号发得太早/太晚，可能一个在途请求都没有（那这次就没测到排水）。
脚本会记录 `inflight_at_drain`（停机日志里的数）并单独报告；
它 **> 0** 才算这次真的撞到了排水窗口。
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import httpx

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        with contextlib.suppress(OSError, ValueError):
            _stream.reconfigure(encoding="utf-8", errors="replace")

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import regression_probes as probes  # noqa: E402

PORT = 8021
BASE = f"http://127.0.0.1:{PORT}"
LOG_PATH = BACKEND / ".tmp" / "shutdown-probe.log"
WORKERS = 6
ITEMS_PER_REQUEST = 100  # 顶格：`domain/purchase.py` 的 MAX_ITEMS=100，超一行就是 422
SIGNAL_AFTER_SECONDS = 1.2

failures: list[str] = []


def check(ok: bool, title: str, evidence: str = "") -> None:
    print(("  [OK] " if ok else "  [FAIL] ") + title + (f"  <- {evidence}" if evidence else ""))
    if not ok:
        failures.append(title)


def _signal(proc: subprocess.Popen[bytes]) -> str:
    """给子进程发"优雅终止"信号。Windows 用 CTRL_BREAK（uvicorn 监听 SIGBREAK）。"""
    if sys.platform == "win32":
        os.kill(proc.pid, signal.CTRL_BREAK_EVENT)  # type: ignore[attr-defined]
        return "CTRL_BREAK_EVENT"
    proc.send_signal(signal.SIGTERM)
    return "SIGTERM"


def _start_server() -> subprocess.Popen[bytes]:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    log = LOG_PATH.open("wb")
    env = os.environ.copy()
    # 端口写进环境只是给日志看的；uvicorn 从这里读不到，命令行才是权威
    env["SHUTDOWN_PROBE_PORT"] = str(PORT)
    command = [
        sys.executable,
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(PORT),
        "--log-level",
        "info",
    ]
    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
    proc = subprocess.Popen(  # noqa: S603 - 命令固定、参数由本文件给出
        command,
        cwd=str(BACKEND),
        stdout=log,
        stderr=subprocess.STDOUT,
        env=env,
        creationflags=creationflags,
    )
    proc._log_handle = log  # type: ignore[attr-defined]  # noqa: SLF001 - 退出时一起关
    return proc


def _wait_ready(timeout: float = 40.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _server_alive() is False:
            return False
        try:
            response = httpx.get(f"{BASE}/health/live", timeout=2.0)
            if response.status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    return False


_server_pid: int | None = None


def _server_alive() -> bool:
    if _server_pid is None:
        return True
    return _is_running(_server_pid)


def _is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _login(username: str) -> httpx.Client:
    """登录到**探针自己的** 8021 端口（`probes.login` 指向 8000，不能用）。"""
    login = httpx.Client(base_url=BASE, timeout=15.0)
    response = login.post(
        "/api/v1/auth/login",
        json={"username": username, "password": probes.PASSWORD},
    )
    if response.status_code != 200:
        login.close()
        raise SystemExit(f"登录失败 {username}: {response.status_code} {response.text}")
    return login


def _invariants(request_ids: Sequence[str]) -> list[str]:
    """回查：非草稿必须有审批链；有审批链必须有任务（这才是"半截"）。"""
    sys.path.insert(0, str(BACKEND))
    from sqlalchemy import select  # noqa: PLC0415

    from app.database import SessionFactory  # noqa: PLC0415
    from app.infrastructure.records.approval import (  # noqa: PLC0415
        ApprovalFlowRecord,
        ApprovalTaskRecord,
    )
    from app.infrastructure.records.purchase import PurchaseRequestRecord  # noqa: PLC0415

    ids = [uuid.UUID(item) for item in request_ids]

    async def run() -> list[str]:
        problems: list[str] = []
        async with SessionFactory() as session:
            rows = (
                await session.execute(
                    select(
                        PurchaseRequestRecord.id,
                        PurchaseRequestRecord.code,
                        PurchaseRequestRecord.status,
                    ).where(PurchaseRequestRecord.id.in_(ids))
                )
            ).all()
            flows = (
                await session.execute(
                    select(
                        ApprovalFlowRecord.request_id,
                        ApprovalFlowRecord.id,
                    ).where(ApprovalFlowRecord.request_id.in_(ids))
                )
            ).all()
            flow_ids = [row[1] for row in flows]
            task_counts = dict.fromkeys(flow_ids, 0)
            if flow_ids:
                tasks = (
                    await session.execute(
                        select(ApprovalTaskRecord.flow_id).where(
                            ApprovalTaskRecord.flow_id.in_(flow_ids)
                        )
                    )
                ).scalars()
                for flow_id in tasks:
                    task_counts[flow_id] = task_counts.get(flow_id, 0) + 1

        flows_by_request: dict[uuid.UUID, list[uuid.UUID]] = {}
        for request_id, flow_id in flows:
            flows_by_request.setdefault(request_id, []).append(flow_id)

        for request_id, code, status in rows:
            anchored = flows_by_request.get(request_id, [])
            if status != "DRAFT" and not anchored:
                problems.append(f"{code} 状态 {status} 却没有审批链")
            for flow_id in anchored:
                if task_counts.get(flow_id, 0) == 0:
                    problems.append(f"{code} 的审批链没有任何任务")
        return problems

    return probes._run_db(run)  # noqa: SLF001 - 复用探针脚本的会话装配


def main() -> int:
    stamp = uuid.uuid4().hex[:6].upper()
    global _server_pid

    print("=" * 72)
    print("M17.1 优雅停机探针：起独立服务 → 提交在途时发信号 → 回查半截状态")
    print("=" * 72)

    # 先起服务再建数据：建部门/品类/预算走的是**这个服务**的接口，
    # 不能借正在跑的 8000（那会让"端口 8021 上到底有没有服务"变成未验证前提）。
    proc = _start_server()
    _server_pid = proc.pid

    request_ids: list[str] = []
    # 用户名一律 `probe-` 前缀：`probes.cleanup` 按这个前缀收账号，
    # 不然删部门会被 users.department_id 外键挡住（实测踩到）
    admin_name = probes.make_user(f"probe-t17a-{stamp}", ["ADMIN"], None)
    requester_name = f"probe-t17r-{stamp}".lower()
    manager_name = f"probe-t17m-{stamp}".lower()
    dept_id = ""
    cat_id = ""

    stop = threading.Event()
    results: list[tuple[str, int | str, float]] = []  # (阶段, 状态码或异常名, 完成时刻)
    started_at = time.time()

    def worker(index: int, login: httpx.Client) -> None:
        try:
            # 每线程固定跑几轮：信号之后连接会被拒，循环要能自己收敛，
            # 否则 `join(timeout)` 只是在等一个永远不会结束的东西。
            for _ in range(6):
                if stop.is_set():
                    return
                try:
                    draft = login.post(
                        "/api/v1/requests",
                        json={"category_id": cat_id, "title": f"停机探针-{index}"},
                    )
                    if draft.status_code != 201:
                        results.append(("draft", draft.status_code, time.time()))
                        return
                    body = draft.json()
                    request_ids.append(body["id"])
                    # 明细条数刻意写多：提交事务要插入这么多行，才会"在途"足够久
                    items = login.put(
                        f"/api/v1/requests/{body['id']}/items",
                        json={
                            "version": body["version"],
                            "items": [
                                {
                                    "name": f"停机探针物资-{n}",
                                    "quantity": 1,
                                    "unit": "件",
                                    "unit_price_fen": 100,
                                }
                                for n in range(ITEMS_PER_REQUEST)
                            ],
                        },
                    )
                    if items.status_code != 200:
                        results.append(("items", items.status_code, time.time()))
                        return
                    submitted = login.post(
                        f"/api/v1/requests/{body['id']}/submit",
                        json={"version": items.json()["version"]},
                        headers={"Idempotency-Key": uuid.uuid4().hex},
                    )
                    results.append(("submit", submitted.status_code, time.time()))
                except httpx.HTTPError as exc:
                    results.append(("submit", type(exc).__name__, time.time()))
                    return
        finally:
            login.close()

    try:
        check(_wait_ready(), f"独立服务在 {PORT} 端口启动（{BASE}）")
        if failures:
            return 1

        admin = _login(admin_name)
        department = admin.post(
            "/api/v1/admin/departments",
            json={"name": "停机探针部", "code": f"TDEP-S{stamp}"},
        )
        check(department.status_code == 201, "建探针部门", f"{department.status_code} {department.text[:80]}")
        category = admin.post(
            "/api/v1/admin/categories",
            json={
                "name": "停机探针品类",
                "code": f"TCAT-S{stamp}",
                "approval_policy": probes.ONE_STEP_POLICY,
            },
        )
        check(category.status_code == 201, "建探针品类（一级策略）", f"{category.status_code} {category.text[:80]}")
        if failures:
            return 1
        dept_id, cat_id = department.json()["id"], category.json()["id"]
        admin.post(
            "/api/v1/admin/budgets",
            json={
                "department_id": dept_id,
                "category_id": cat_id,
                "year": datetime.now(UTC).year,
                "amount_fen": 100_000_000,
            },
        )
        # 申请人必须挂在部门下，否则看不到自己的申请；提交要有人可审
        probes.make_user(requester_name, ["REQUESTER"], dept_id)
        probes.make_user(manager_name, ["DEPT_MANAGER"], dept_id)

        # 先各自登录好再开跑：登录要跑 150ms 的 bcrypt，
        # 放在线程里会让"信号来时已经有请求在途"变成碰运气（实测信号到时 6 个线程都还在算哈希）。
        clients = [_login(requester_name) for _ in range(WORKERS)]
        threads = [
            threading.Thread(target=worker, args=(i, clients[i]), daemon=True)
            for i in range(WORKERS)
        ]
        for thread in threads:
            thread.start()

        time.sleep(SIGNAL_AFTER_SECONDS)
        signaled_at = time.time()
        sent = _signal(proc)
        print(f"  → 已在提交进行中发送 {sent}（t+{signaled_at - started_at:.2f}s）")

        for thread in threads:
            thread.join(timeout=15)
        stop.set()

        try:
            exit_code = proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            exit_code = -1
        # Windows 实测（uvicorn 0.54.0，单独的 exitcode 小实验）：CTRL_BREAK 触发
        # 优雅停机后进程退出码是 **3**，不是 0 —— 平台相关，不能当成"没优雅退出"。
        # 真正的证据是日志里的 drain 行与 "Application shutdown complete"。
        check(
            exit_code in (0, 3),
            f"进程按优雅停机路径退出（退出码 {exit_code}，本机 CTRL_BREAK 实测为 3）",
        )

        log_text = LOG_PATH.read_text(encoding="utf-8", errors="replace")
        check("Application shutdown complete" in log_text, "日志确认 lifespan 走完（dispose 之后才退出）")
        drain_lines = [line for line in log_text.splitlines() if "shutdown drain" in line]
        check(bool(drain_lines), "停机日志里有 drain 汇总行", drain_lines[-1][-120:] if drain_lines else "无")
        inflight = 0
        if drain_lines:
            with contextlib.suppress(ValueError, IndexError):
                inflight = int(drain_lines[-1].split("inflight_at_drain=")[1].split()[0])
        check("drained=True" in (drain_lines[-1] if drain_lines else ""), "在途请求全部做完才释放连接池")

        statuses = [str(item[1]) for item in results]
        check(
            not any(status.startswith("5") for status in statuses),
            "没有任何请求返回 5xx（停机不该把在途请求变成服务器错误）",
            f"状态汇总={sorted(set(statuses))}",
        )
        after_signal = [
            result for result in results if result[0] == "submit" and result[2] >= signaled_at
        ]
        after_signal_ok = any(result[1] == 200 for result in after_signal)
        check(
            after_signal_ok,
            "信号之后仍有提交成功返回 200（说明等到了在途请求做完）",
            f"信号后提交 {len(after_signal)} 次，成功 "
            f"{sum(1 for r in after_signal if r[1] == 200)} 次",
        )
        # uvicorn 在 Windows 上收到 CTRL_BREAK 后**自己就会先等在途连接结束**，
        # 然后才跑 lifespan；所以 `inflight_at_drain` 常常是 0 ——
        # 这不代表排水代码没生效，而是"轮到它时活已经被等完了"。
        # 判据因此放宽成：排水窗口承过压（>0）**或**信号后确有 200。
        check(
            inflight > 0 or after_signal_ok,
            "停机期间在途请求被等完（排水窗口承压，或 uvicorn 已代为等完）",
            f"inflight_at_drain={inflight}，信号后成功提交={after_signal_ok}",
        )

        problems = _invariants(request_ids)
        check(
            not problems,
            "数据库里没有半截事务",
            "；".join(problems[:3]) if problems else f"回查 {len(request_ids)} 张单",
        )

        if failures:
            print("\n失败明细：")
            for item in failures:
                print(f"  - {item}")
            print(f"服务日志：{LOG_PATH}")
            return 1
        print("\n结论：信号来时在途请求被等完，进程干净退出，没有半截审批链。")
        return 0
    finally:
        stop.set()
        if proc.poll() is None:
            proc.kill()
        log_handle = getattr(proc, "_log_handle", None)
        if log_handle is not None:
            log_handle.close()
        probes.cleanup(
            request_ids,
            [admin_name, requester_name, manager_name],
            [cat_id] if cat_id else [],
            [dept_id] if dept_id else [],
        )
        print("已清理本次探针数据（账号 / 部门 / 品类 / 申请）。")


if __name__ == "__main__":
    sys.exit(main())
