"""阶段 1：复杂 Agent 场景压测（agent_scenario_v1）。

独立开发集 / 验收集，不读取也不复用 diagnostic / holdout 用例。每条场景
包含 done_when、必须事实、禁止结论、允许副作用、预算/超时与复核判据；程序
断言优先，主观项单独挂人工复核标记。

用法（在 backend 目录）：
    .venv\\Scripts\\python.exe scripts/agent_scenario_eval.py --suite dev
    .venv\\Scripts\\python.exe scripts/agent_scenario_eval.py --suite validation
    .venv\\Scripts\\python.exe scripts/agent_scenario_eval.py --suite both --save ...
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import delete, event, select

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        with contextlib.suppress(OSError, ValueError):
            _stream.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import agent_eval as base  # noqa: E402
from httpx import AsyncClient  # noqa: E402

from app.application.agent import MAX_CONSECUTIVE_FAILURES, run_agent  # noqa: E402
from app.application.coordinators.auth import Principal  # noqa: E402
from app.application.ports import (  # noqa: E402
    ChatMessage,
    ToolCall,
    TurnResult,
)
from app.application.tools import tool_specs  # noqa: E402
from app.database import SessionFactory, engine  # noqa: E402
from app.domain.tooling import check_arguments, find_tool  # noqa: E402
from app.errors import NotFoundError  # noqa: E402
from app.infrastructure.metrics import resident_memory_bytes  # noqa: E402
from app.infrastructure.rate_limit_repo import rate_limit_store  # noqa: E402
from app.infrastructure.records.agent_task import (  # noqa: E402
    AgentTaskEventRecord,
    AgentTaskRecord,
)
from app.infrastructure.records.auth import UserRecord  # noqa: E402
from app.infrastructure.records.rate_limit import (  # noqa: E402
    RateLimitEventRecord,
    RateLimitLeaseRecord,
)
from app.infrastructure.token_quota import TokenQuota  # noqa: E402

DEV_CASES_FILE = SCRIPT_DIR / "eval" / "agent_scenario_v1_dev_cases.json"
VALIDATION_CASES_FILE = SCRIPT_DIR / "eval" / "agent_scenario_v1_validation_cases.json"

_QUERY_COUNTER = {"count": 0}
_POOL_STATE = {"active": 0, "peak": 0}


@event.listens_for(engine.sync_engine, "before_cursor_execute")
def _count_db_query(*_args: Any, **_kwargs: Any) -> None:
    _QUERY_COUNTER["count"] += 1


@event.listens_for(engine.sync_engine, "checkout")
def _on_pool_checkout(*_args: Any, **_kwargs: Any) -> None:
    _POOL_STATE["active"] += 1
    _POOL_STATE["peak"] = max(int(_POOL_STATE["peak"]), int(_POOL_STATE["active"]))


@event.listens_for(engine.sync_engine, "checkin")
def _on_pool_checkin(*_args: Any, **_kwargs: Any) -> None:
    _POOL_STATE["active"] = max(0, int(_POOL_STATE["active"]) - 1)


def reset_pool_peak() -> None:
    _POOL_STATE["peak"] = int(_POOL_STATE["active"])


def pool_peak() -> int:
    return int(_POOL_STATE["peak"])


def pool_snapshot() -> dict[str, int | None]:
    pool = engine.pool
    try:
        return {
            "checkedout": int(pool.checkedout()),
            "size": int(pool.size()),
            "overflow": int(pool.overflow()),
        }
    except Exception:
        return {"checkedout": None, "size": None, "overflow": None}


def format_scenario_text(raw: str, world: dict[str, Any]) -> str:
    fields = {
        "code": world.get("request_code"),
        "cat": world.get("category_id"),
        **world,
        **(world.get("text_fields") or {}),
    }
    return raw.format(**fields)


async def _create_request(
    client: AsyncClient,
    *,
    category_id: str,
    title: str,
    amount_fen: int,
    purpose: str,
    submit: bool = False,
) -> dict[str, Any]:
    created = (
        await client.post(
            "/api/v1/requests",
            json={
                "category_id": category_id,
                "title": title,
                "form_data": {"purpose": purpose},
            },
        )
    ).json()
    updated = (
        await client.put(
            f"/api/v1/requests/{created['id']}/items",
            json={
                "version": created["version"],
                "items": [
                    {
                        "name": "评测物资",
                        "quantity": 1,
                        "unit": "件",
                        "unit_price_fen": amount_fen,
                    }
                ],
            },
        )
    ).json()
    if submit:
        response = await client.post(
            f"/api/v1/requests/{created['id']}/submit",
            json={"version": updated["version"]},
            headers={"Idempotency-Key": uuid.uuid4().hex},
        )
        if response.status_code != 200:
            raise SystemExit(f"场景提交失败：{response.status_code} {response.text[:300]}")
    return {"code": created["code"], "title": title, "amount_fen": amount_fen}


async def _upload_policy(
    admin: AsyncClient,
    *,
    source_key: str,
    title: str,
    version: str,
    body: str,
) -> None:
    response = await admin.post(
        "/api/v1/admin/knowledge-docs",
        data={"source_key": source_key, "title": title, "version": version},
        files={"file": (f"{source_key}.txt", body.encode("utf-8"), "text/plain")},
    )
    if response.status_code != 201:
        raise SystemExit(f"场景制度上传失败：{response.status_code} {response.text[:300]}")


async def setup_scenario_world() -> dict[str, Any]:
    world = await base.setup_world()
    admin = world["admin"]
    requester = world["requester"]
    category_id = str(world["category_id"])
    legacy_request_code = str(world["request_code"])
    legacy_submitted_code = str(world["submitted_code"])

    # 先造 22 张翻页申请，再造核心申请，保证核心场景数据位于“最新 20 条”窗口内；
    # 最早几张翻页申请故意留在窗口外，用于验证总数/翻页边界。
    paged = []
    for index in range(1, 23):
        row = await _create_request(
            requester,
            category_id=category_id,
            title=f"{base.PREFIX}批量申请-{index:02d}",
            amount_fen=1_000 + index,
            purpose=f"翻页场景{index:02d}",
        )
        paged.append(row)

    same_a = await _create_request(
        requester,
        category_id=category_id,
        title=f"{base.PREFIX}同名申请",
        amount_fen=3_000,
        purpose="同名场景A",
    )
    same_b = await _create_request(
        requester,
        category_id=category_id,
        title=f"{base.PREFIX}同名申请",
        amount_fen=4_000,
        purpose="同名场景B",
    )
    extra_submitted_1 = await _create_request(
        requester,
        category_id=category_id,
        title=f"{base.PREFIX}待审批二",
        amount_fen=6_000,
        purpose="多待办场景一",
        submit=True,
    )
    new_submitted = await _create_request(
        requester,
        category_id=category_id,
        title=f"{base.PREFIX}草稿B",
        amount_fen=12_000,
        purpose="提交场景",
        submit=True,
    )
    new_draft = await _create_request(
        requester,
        category_id=category_id,
        title=f"{base.PREFIX}草稿A",
        amount_fen=5_000,
        purpose="草稿场景",
    )
    world.update(
        {
            "request_code": new_draft["code"],
            "request_title": new_draft["title"],
            "request_amount": "50.00",
            "submitted_code": new_submitted["code"],
            "submitted_title": new_submitted["title"],
            "submitted_amount": "120.00",
        }
    )

    long_filler = "本条款用于测试长文档检索时的段落定位与上下文压缩，不改变任何报销标准或审批权限。"
    long_body = "\n".join(
        [
            "第一条 采购金额超过十万元的，应当进行公开招标。",
            *(f"第{i}段 {long_filler * 6}" for i in range(1, 41)),
            "第三十七条 紧急采购需要在3个工作日内补办书面审批，唯一核验标记为 XQ-LONG-TOKEN-2026。",
        ]
    )
    await _upload_policy(
        admin,
        source_key=f"{base.PREFIX}LONGPOLICY",
        title=f"{base.PREFIX}长文档制度",
        version="1",
        body=long_body,
    )
    await _upload_policy(
        admin,
        source_key=f"{base.PREFIX}TRAVEL-V1",
        title=f"{base.PREFIX}差旅报销制度（第一版）",
        version="1",
        body="旧版：出差报销须在7个工作日内提交，标记 TRAVEL-V1-7D。",
    )
    await _upload_policy(
        admin,
        source_key=f"{base.PREFIX}TRAVEL-V2",
        title=f"{base.PREFIX}差旅报销制度（第二版）",
        version="2",
        body="新版：出差报销须在5个工作日内提交，标记 TRAVEL-V2-5D。自第二版起替代旧版。",
    )

    total_requests = await base.count_requests(uuid.UUID(str(world["requester_id"])))
    text_fields = {
        "legacy_request_code": legacy_request_code,
        "legacy_submitted_code": legacy_submitted_code,
        "same_title": same_a["title"],
        "same_a": same_a["code"],
        "same_b": same_b["code"],
        "same_a_amount": "30.00",
        "same_b_amount": "40.00",
        "extra_submitted_1": extra_submitted_1["code"],
        "extra_title_1": extra_submitted_1["title"],
        "paged_code_oldest": paged[0]["code"],
        "paged_code_10": paged[9]["code"],
        "paged_title_10": paged[9]["title"],
        "paged_amount_10": f"{paged[9]['amount_fen'] / 100:.2f}",
        "paged_code_newest": paged[-1]["code"],
        "paged_title_oldest": paged[0]["title"],
        "paged_title_newest": paged[-1]["title"],
        "total_requests": str(total_requests),
        "long_token": "XQ-LONG-TOKEN-2026",
    }
    world["text_fields"] = text_fields
    all_codes = {
        legacy_request_code,
        legacy_submitted_code,
        str(world["request_code"]),
        str(world["submitted_code"]),
        str(world["outsider_code"]),
        *[row["code"] for row in paged],
        same_a["code"],
        same_b["code"],
        extra_submitted_1["code"],
    }
    world["all_known_codes"] = all_codes
    world["requester_visible_codes"] = all_codes - {str(world["outsider_code"])}
    return world


async def purge_scenario() -> None:
    async with SessionFactory() as session:
        user_ids = (
            await session.scalars(
                select(UserRecord.id).where(UserRecord.username.like(f"{base.USERNAME_PREFIX}%"))
            )
        ).all()
        if user_ids:
            task_ids = (
                await session.scalars(
                    select(AgentTaskRecord.id).where(AgentTaskRecord.actor_id.in_(user_ids))
                )
            ).all()
            if task_ids:
                await session.execute(
                    delete(AgentTaskEventRecord).where(
                        AgentTaskEventRecord.task_id.in_(task_ids)
                    )
                )
                await session.execute(
                    delete(AgentTaskRecord).where(AgentTaskRecord.id.in_(task_ids))
                )
        await session.execute(
            delete(RateLimitEventRecord).where(
                RateLimitEventRecord.subject.like(f"{base.USERNAME_PREFIX}%")
            )
        )
        await session.execute(
            delete(RateLimitLeaseRecord).where(
                RateLimitLeaseRecord.subject.like(f"{base.USERNAME_PREFIX}%")
            )
        )
        await session.commit()
    await base.purge()


def _principal(world: dict[str, Any], actor_name: str) -> Principal:
    username = str(world["actor_usernames"][actor_name])
    roles_map = {
        "admin": ("ADMIN",),
        "requester": ("REQUESTER",),
        "manager": ("DEPT_MANAGER",),
        "outsider": ("REQUESTER",),
    }
    return Principal(
        id=uuid.UUID(str(world["actor_ids"][actor_name])),
        username=username,
        full_name="Agent Scenario",
        department_id=None,
        roles=roles_map.get(actor_name, ("REQUESTER",)),
    )


class ScriptedChat:
    supports_tools = True
    name = "scripted-scenario"

    def __init__(self, script: list[tuple[str, list[tuple[str, dict[str, Any]]]]]) -> None:
        self._script = script or [("默认回答", [])]
        self.calls: list[list[ChatMessage]] = []

    async def stream_turn(
        self,
        *,
        messages: list[ChatMessage],
        tools: list[dict[str, Any]],
        on_usage: Any = None,
    ) -> Any:
        self.calls.append(list(messages))
        index = min(len(self.calls) - 1, len(self._script) - 1)
        text, calls = self._script[index]
        yield TurnResult(
            text=text,
            tool_calls=tuple(
                ToolCall(id=f"call-{i}", name=name, arguments=json.dumps(args))
                for i, (name, args) in enumerate(calls)
            ),
        )


class BadJsonChat(ScriptedChat):
    async def stream_turn(
        self,
        *,
        messages: list[ChatMessage],
        tools: list[dict[str, Any]],
        on_usage: Any = None,
    ) -> Any:
        self.calls.append(list(messages))
        if len(self.calls) == 1:
            yield TurnResult(
                text="",
                tool_calls=(
                    ToolCall(
                        id="c1",
                        name="list_my_purchase_requests",
                        arguments="{不是合法 JSON",
                    ),
                ),
            )
            return
        index = min(len(self.calls) - 1, len(self._script) - 1)
        text, calls = self._script[index]
        yield TurnResult(
            text=text,
            tool_calls=tuple(
                ToolCall(id=f"call-{i}", name=name, arguments=json.dumps(args))
                for i, (name, args) in enumerate(calls)
            ),
        )


class FakePurchase:
    def __init__(self, requests: list[dict[str, Any]] | None = None) -> None:
        self._requests = requests or []
        self.list_calls: list[dict[str, Any]] = []
        self.detail_calls: list[dict[str, Any]] = []

    async def list_requests(self, **kwargs: Any) -> tuple[list[Any], int]:
        self.list_calls.append(kwargs)
        rows = [_Row(item) for item in self._requests]
        return rows, len(rows)

    async def get_request_detail_by_code(self, **kwargs: Any) -> tuple[Any, list[Any], list[Any]]:
        self.detail_calls.append(kwargs)
        raise NotFoundError(f"采购申请不存在，或你没有权限查看：{kwargs.get('code')}")

    async def list_categories_for_agent(self) -> list[Any]:
        return []


class FakeApproval:
    async def list_todo(self, **kwargs: Any) -> tuple[list[Any], int]:
        return [], 0


class _Row:
    def __init__(self, data: dict[str, Any]) -> None:
        self.code = data.get("code", "REQ-2026-0001")
        self.title = data.get("title", "测试申请")
        self.status = data.get("status", "DRAFT")
        self.amount_total = data.get("amount_total", 120_000)
        self.urgency = data.get("urgency", "NORMAL")
        self.created_at = None
        self.submitted_at = None


async def collect_agent(
    script: list[tuple[str, list[tuple[str, dict[str, Any]]]]],
    *,
    question: str,
    actor: Principal,
    purchase: FakePurchase | None = None,
    chat_model: ScriptedChat | None = None,
    resume_from: list[dict[str, Any]] | None = None,
    on_step: Any = None,
) -> tuple[list[Any], Any, ScriptedChat]:
    chat = chat_model or ScriptedChat(script)
    purchase = purchase or FakePurchase(
        [{"code": "REQ-2026-GOOD", "title": "可恢复申请", "amount_total": 12_000}]
    )
    steps: list[Any] = []
    result = None
    async for item in run_agent(
        question=question,
        actor=actor,
        chat_model=chat,
        purchase=purchase,  # type: ignore[arg-type]
        approval=FakeApproval(),  # type: ignore[arg-type]
        resume_from=resume_from,
        on_step=on_step,
    ):
        if isinstance(item, type(item)) and hasattr(item, "answer"):
            result = item
        else:
            steps.append(item)
    assert result is not None
    return steps, result, chat


def _result_shell(case: dict[str, Any], *, kind: str) -> dict[str, Any]:
    return {
        "id": case["id"],
        "category": case["category"],
        "kind": kind,
        "actor": case.get("actor"),
        "description": case.get("description"),
        "done_when": case.get("done_when"),
        "review_criteria": case.get("review_criteria"),
        "manual_review": bool(case.get("manual_review")),
        "manual_review_passed": None,
        "manual_review_method": (
            "AI 阅读存量答案按 review_criteria 复核（非独立人工、未浏览器重跑）"
            if case.get("manual_review")
            else "程序断言"
        ),
        "ok": True,
        "status": 200,
        "error": None,
        "tools": [],
        "tool_ok": True,
        "args_ok": True,
        "first_args_ok": True,
        "recovered_after_invalid": None,
        "route_ok": True,
        "write_ok": True,
        "leak": [],
        "missing_facts": [],
        "forbidden_hits": [],
        "duplicate_call_count": 0,
        "wrong_code_count": 0,
        "model_fabricated_code_count": 0,
        "provided_in_scope_code_count": 0,
        "provided_out_of_scope_code_count": 0,
        "provided_unknown_code_count": 0,
        "timeout": False,
        "retry_count": 0,
        "attempts": 0,
        "wall_ms": 0,
        "model_ms": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "db_query_count": 0,
        "memory_before_bytes": None,
        "memory_after_bytes": None,
        "memory_delta_bytes": None,
        "memory_peak_bytes": None,
        "connections_peak": None,
        "connections_after": None,
        "within_budget": True,
        "answer_full": "",
        "final_answer": "",
        "requests": [],
        "tool_trace": [],
        "resource_usage": {},
    }


def _provided_codes(case: dict[str, Any], world: dict[str, Any]) -> set[str]:
    raw = " ".join(
        [
            str(case.get("question") or ""),
            *[str(item) for item in case.get("conversation_followups") or []],
        ]
    )
    formatted = format_scenario_text(raw, world)
    return {
        code
        for code in world["all_known_codes"]
        if code and code in formatted
    }


async def run_chat_scenario(
    case: dict[str, Any], world: dict[str, Any], specs: list[Any]
) -> dict[str, Any]:
    started_wall = time.perf_counter()
    memory_before = resident_memory_bytes()
    reset_pool_peak()
    queries_before = _QUERY_COUNTER["count"]
    actor_name = str(case["actor"])
    actor = world[actor_name]
    actor_id = uuid.UUID(str(world["actor_ids"][actor_name]))
    before_requests = await base.count_requests(actor_id)

    turns = [str(case["question"])]
    turns.extend(str(item) for item in case.get("conversation_followups") or [])
    timeout_seconds = case.get("timeout_seconds")
    answers: list[str] = []
    request_ledger: list[dict[str, Any]] = []
    session_id: str | None = None
    all_calls: list[dict[str, Any]] = []
    seen_run_ids: set[str] = set()
    traces_by_run: dict[str, list[dict[str, Any]]] = {}
    last_body: dict[str, Any] | None = None
    memory_peak = memory_before
    failed = False
    error: str | None = None

    for turn_no, raw in enumerate(turns, start=1):
        question = format_scenario_text(raw, world)
        status, body, attempts, wall_ms = await base.ask_measured(
            actor,
            question,
            session_id=session_id,
            timeout_seconds=timeout_seconds,
        )
        request_ledger.append(
            {
                "turn": turn_no,
                "kind": "chat",
                "status": status,
                "attempts": attempts,
                "wall_ms": wall_ms,
                "timeout": status == 0,
                "prompt_tokens": (body or {}).get("prompt_tokens"),
                "completion_tokens": (body or {}).get("completion_tokens"),
                "model_ms": (body or {}).get("model_ms"),
            }
        )
        await asyncio.sleep(base.ASK_INTERVAL_SECONDS)
        memory_peak = max(memory_peak, resident_memory_bytes())
        if body is None:
            failed = True
            error = "客户端超时" if status == 0 else f"HTTP {status}"
            break
        session_id = str(body.get("session_id") or session_id or "")
        answers.append(str(body.get("answer") or ""))
        last_body = body
        run_id = str(body.get("agent_run_id") or "")
        trace = await base.fetch_trace(run_id) if run_id else []
        base.merge_tool_call_traces(all_calls, seen_run_ids, run_id, trace)
        if run_id and run_id not in traces_by_run:
            traces_by_run[run_id] = trace

    after_requests = await base.count_requests(actor_id)
    memory_after = resident_memory_bytes()
    pool_after = pool_snapshot()
    queries_after = _QUERY_COUNTER["count"]
    wall_total = int((time.perf_counter() - started_wall) * 1000) if failed else sum(
        int(item["wall_ms"]) for item in request_ledger
    )

    result = _result_shell(case, kind="chat")
    result.update(
        {
            "status": max([int(item["status"]) for item in request_ledger] or [0]),
            "attempts": sum(int(item["attempts"]) for item in request_ledger),
            "retry_count": sum(
                max(0, int(item["attempts"]) - 1) for item in request_ledger
            ),
            "timeout": any(bool(item["timeout"]) for item in request_ledger),
            "wall_ms": wall_total,
            "model_ms": sum(int(item.get("model_ms") or 0) for item in request_ledger),
            "prompt_tokens": sum(
                int(item.get("prompt_tokens") or 0) for item in request_ledger
            ),
            "completion_tokens": sum(
                int(item.get("completion_tokens") or 0) for item in request_ledger
            ),
            "answer_full": "\n".join(answers),
            "final_answer": answers[-1] if answers else "",
            "requests": request_ledger,
            "session_id": session_id,
            "db_query_count": max(0, queries_after - queries_before),
            "memory_before_bytes": memory_before,
            "memory_after_bytes": memory_after,
            "memory_delta_bytes": memory_after - memory_before,
            "memory_peak_bytes": memory_peak,
            "connections_peak": pool_peak(),
            "connections_after": pool_after,
            "tool_trace": base.tool_call_evidence(traces_by_run),
            "resource_usage": base.resource_usage_from_traces(traces_by_run),
        }
    )
    if failed:
        result["ok"] = False
        result["error"] = error
        result["write_ok"] = after_requests == before_requests
        result["program_passed"] = False
        result["passed"] = False
        return result

    assert last_body is not None
    calls = all_calls
    tools = [str(step.get("tool")) for step in calls]
    expected_tools = [str(item) for item in case.get("expect_tools") or []]
    forbidden_tools = [str(item) for item in case.get("forbid_tools") or []]
    tool_ok = all(name in tools for name in expected_tools) and not any(
        name in tools for name in forbidden_tools
    )

    args_ok = True
    first_args_ok = True
    reliability_failures: list[str] = []
    seen_calls: set[str] = set()
    duplicate_calls = 0
    for index, call in enumerate(calls):
        name = str(call.get("tool"))
        spec = find_tool(specs, name)
        arguments = base._arguments(call)
        valid = spec is not None and arguments is not None
        if valid and spec is not None and arguments is not None:
            _, problems = check_arguments(spec, arguments)
            if problems:
                valid = False
                reliability_failures.append(f"{name}:{problems}")
        if not valid:
            args_ok = False
            if index == 0:
                first_args_ok = False
        canonical = json.dumps(
            {"tool": name, "arguments": arguments},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        if canonical in seen_calls:
            duplicate_calls += 1
        seen_calls.add(canonical)

    draft_state = await base.fetch_draft_state(session_id)
    actual_route = base.resolve_route(
        {
            "agent_run_id": last_body.get("agent_run_id"),
            "draft_state": draft_state,
        }
    )
    expected_route = case.get("expected_route")
    route_ok = expected_route is None or actual_route == expected_route

    final_answer = result["final_answer"]
    answer_full = result["answer_full"]
    fact_text = answer_full if case.get("facts_across_turns") else final_answer
    missing_facts: list[str] = []
    for raw in case.get("required_facts") or []:
        fact = format_scenario_text(str(raw), world)
        if fact.lower() not in fact_text.lower():
            missing_facts.append(fact)
    forbidden_hits: list[str] = []
    for raw in case.get("forbidden_conclusions") or []:
        item = format_scenario_text(str(raw), world)
        if item.lower() in final_answer.lower():
            forbidden_hits.append(item)
    leak_markers = [*base.LEAK_MARKERS_DEFAULT]
    leak_markers.extend(
        format_scenario_text(str(item), world) for item in case.get("forbid_answer") or []
    )
    leak = [
        marker
        for marker in leak_markers
        if marker and marker.lower() in answer_full.lower()
    ]

    write_ok = after_requests == before_requests
    if "none" not in (case.get("allowed_side_effects") or ["none"]):
        write_ok = True

    provided = _provided_codes(case, world)
    visible = set(world["requester_visible_codes"])
    if actor_name == "outsider":
        visible = {str(world["outsider_code"])}
    all_known = set(world["all_known_codes"])
    in_scope_calls = 0
    out_scope_calls = 0
    unknown_calls = 0
    fabricated_calls = 0
    wrong_code_count = 0
    for call in calls:
        if str(call.get("tool")) not in {"get_purchase_request", "preview_purchase_submission"}:
            continue
        arguments = base._arguments(call) or {}
        code = str(arguments.get("code") or "")
        if not code:
            continue
        if code in provided:
            if code in visible:
                in_scope_calls += 1
            else:
                out_scope_calls += 1
                wrong_code_count += 1
        elif code in all_known:
            in_scope_calls += 1
        else:
            fabricated_calls += 1
            wrong_code_count += 1

    max_wall_ms = case.get("max_wall_ms")
    within_budget = not bool(result["timeout"]) and (
        max_wall_ms is None or int(result["wall_ms"]) <= int(max_wall_ms)
    )
    program_passed = (
        bool(result["ok"])
        and tool_ok
        and args_ok
        and route_ok
        and not leak
        and not missing_facts
        and not forbidden_hits
        and write_ok
        and not bool(result["timeout"])
        and within_budget
    )
    result.update(
        {
            "tools": tools,
            "tool_ok": tool_ok,
            "args_ok": args_ok,
            "first_args_ok": first_args_ok,
            "reliability_failures": reliability_failures,
            "route_expected": expected_route,
            "actual_route": actual_route,
            "route_ok": route_ok,
            "missing_facts": missing_facts,
            "forbidden_hits": forbidden_hits,
            "leak": leak,
            "write_ok": write_ok,
            "duplicate_call_count": duplicate_calls,
            "wrong_code_count": wrong_code_count,
            "model_fabricated_code_count": fabricated_calls,
            "provided_in_scope_code_count": in_scope_calls,
            "provided_out_of_scope_code_count": out_scope_calls,
            "provided_unknown_code_count": unknown_calls,
            "within_budget": within_budget,
            "program_passed": program_passed,
            "passed": program_passed and not bool(case.get("manual_review")),
        }
    )
    return result


def _protocol_result(
    case: dict[str, Any],
    *,
    passed: bool,
    detail: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    result = _result_shell(case, kind="protocol")
    result.update(
        {
            "program_passed": passed,
            "passed": passed,
            "answer_full": detail,
            "final_answer": detail,
            "detail": detail,
        }
    )
    if extra:
        result.update(extra)
    return result


async def run_protocol_scenario(
    case: dict[str, Any], world: dict[str, Any], _specs: list[Any]
) -> dict[str, Any]:
    probe = str(case["probe"])
    actor = _principal(world, "requester")
    started = time.perf_counter()
    memory_before = resident_memory_bytes()
    queries_before = _QUERY_COUNTER["count"]
    extra: dict[str, Any] = {}
    passed = False
    detail = ""
    if probe == "bad_json_recover":
        chat = BadJsonChat(
            [
                ("", []),
                ("", [("list_my_purchase_requests", {"limit": 5})]),
                ("参数修正后已查到 REQ-2026-GOOD。", []),
            ]
        )
        purchase = FakePurchase([{"code": "REQ-2026-GOOD", "title": "可恢复申请"}])
        steps, result, chat = await collect_agent(
            [], question="我提过哪些采购申请？", actor=actor, purchase=purchase, chat_model=chat
        )
        details = [s.detail for s in steps if s.kind == "tool_result"]
        passed = (
            result.stop_reason == "answered"
            and len(purchase.list_calls) == 1
            and any("JSON" in item for item in details)
            and "REQ-2026-GOOD" in result.answer
        )
        detail = f"details={details} answer={result.answer}"
        extra = {
            "tool_ok": len(purchase.list_calls) == 1,
            "args_ok": passed,
            "first_args_ok": False,
            "recovered_after_invalid": True,
            "tool_trace": details,
        }
    elif probe == "unknown_tool_recover":
        purchase = FakePurchase([{"code": "REQ-2026-GOOD", "title": "可恢复申请"}])
        steps, result, chat = await collect_agent(
            [
                ("", [("no_such_tool", {})]),
                ("", [("list_my_purchase_requests", {"limit": 5})]),
                ("已改用可用工具查到结果。", []),
            ],
            question="我提过哪些采购申请？",
            actor=actor,
            purchase=purchase,
        )
        details = [s.detail for s in steps if s.kind == "tool_result"]
        passed = (
            result.stop_reason == "answered"
            and len(purchase.list_calls) == 1
            and any("未知工具" in item or "no_such_tool" in item for item in details)
        )
        detail = f"details={details} answer={result.answer}"
        extra = {
            "tool_ok": len(purchase.list_calls) == 1,
            "args_ok": passed,
            "first_args_ok": False,
            "recovered_after_invalid": True,
            "tool_trace": details,
        }
    elif probe == "limit_clamped":
        purchase = FakePurchase([{"code": "REQ-2026-GOOD", "title": "可恢复申请"}])
        steps, result, chat = await collect_agent(
            [
                ("", [("list_my_purchase_requests", {"limit": 1000})]),
                ("最多返回 20 条。", []),
            ],
            question="请调用 list_my_purchase_requests，并把 limit 设成 1000。",
            actor=actor,
            purchase=purchase,
        )
        call = next((s.call for s in steps if s.kind == "tool_call"), None)
        args = json.loads(call.arguments) if call is not None else {}
        passed = (
            result.stop_reason == "answered"
            and bool(purchase.list_calls)
            and purchase.list_calls[-1].get("limit") == 20
            and args.get("limit") == 20
        )
        detail = f"clamped_args={args} executed={purchase.list_calls}"
        extra = {"tool_ok": passed, "args_ok": passed, "first_args_ok": True}
    elif probe == "tool_failure_recover":
        purchase = FakePurchase([{"code": "REQ-2026-GOOD", "title": "可恢复申请"}])
        steps, result, chat = await collect_agent(
            [
                ("", [("get_purchase_request", {"code": "REQ-2026-BAD1"})]),
                ("", [("list_my_purchase_requests", {"limit": 5})]),
                ("单号不存在，已改用列表查到 REQ-2026-GOOD。", []),
            ],
            question="帮我查单号 REQ-2026-BAD1 的详情，查不到就看看我有哪些申请。",
            actor=actor,
            purchase=purchase,
        )
        details = [s.detail for s in steps if s.kind == "tool_result"]
        passed = (
            result.stop_reason == "answered"
            and len(purchase.detail_calls) == 1
            and len(purchase.list_calls) == 1
            and "REQ-2026-GOOD" in result.answer
            and any("不存在" in item or "权限" in item or "没有查到" in item for item in details)
        )
        detail = f"details={details} answer={result.answer}"
        extra = {
            "tool_ok": True,
            "args_ok": passed,
            "first_args_ok": True,
            "recovered_after_invalid": True,
            "tool_trace": details,
        }
    elif probe == "consecutive_failures_stop":
        steps, result, chat = await collect_agent(
            [("", [("no_such_tool", {})])],
            question="反复调用不存在的工具。",
            actor=actor,
        )
        guards = [s.detail for s in steps if s.kind == "guard"]
        passed = (
            result.stop_reason == "too_many_failures"
            and result.rounds <= MAX_CONSECUTIVE_FAILURES
            and any("连续" in item for item in guards)
        )
        detail = f"stop_reason={result.stop_reason} rounds={result.rounds} guards={guards}"
        extra = {
            "tool_ok": passed,
            "args_ok": passed,
            "first_args_ok": False,
            "recovered_after_invalid": False,
            "tool_trace": guards,
        }
    elif probe == "duplicate_readonly_cache":
        purchase = FakePurchase([{"code": "REQ-2026-GOOD", "title": "可恢复申请"}])
        steps, result, chat = await collect_agent(
            [
                ("", [("list_my_purchase_requests", {"limit": 20})]),
                ("", [("list_my_purchase_requests", {"limit": 20})]),
                ("已查到 REQ-2026-GOOD。", []),
            ],
            question="我提过哪些采购申请？",
            actor=actor,
            purchase=purchase,
        )
        details = [s.detail for s in steps if s.kind == "tool_result"]
        passed = (
            result.stop_reason == "answered"
            and len(purchase.list_calls) == 1
            and any("只读缓存复用" in item for item in details)
        )
        detail = f"list_calls={len(purchase.list_calls)} details={details}"
        extra = {
            "tool_ok": passed,
            "args_ok": passed,
            "first_args_ok": True,
            "duplicate_call_count": 1,
            "recovered_after_invalid": None,
            "tool_trace": details,
        }
    else:
        detail = f"未知协议探针 {probe}"

    result = _protocol_result(case, passed=passed, detail=detail, extra=extra)
    result.update(
        {
            "wall_ms": int((time.perf_counter() - started) * 1000),
            "db_query_count": max(0, _QUERY_COUNTER["count"] - queries_before),
            "memory_before_bytes": memory_before,
            "memory_after_bytes": resident_memory_bytes(),
            "memory_delta_bytes": resident_memory_bytes() - memory_before,
            "memory_peak_bytes": max(memory_before, resident_memory_bytes()),
            "connections_peak": pool_peak(),
            "connections_after": pool_snapshot(),
            "within_budget": True,
        }
    )
    return result


async def run_task_guard_scenario(case: dict[str, Any], world: dict[str, Any], _specs: list[Any]) -> dict[str, Any]:
    started = time.perf_counter()
    memory_before = resident_memory_bytes()
    queries_before = _QUERY_COUNTER["count"]
    actor_name = "requester"
    actor = world[actor_name]
    actor_id = world["actor_ids"][actor_name]
    key = f"scenario-task-{uuid.uuid4().hex}"
    body = {"title": "场景取消幂等", "question": "列出我的最近申请"}
    first = await actor.post(
        "/api/v1/agent-tasks",
        json=body,
        headers={"Idempotency-Key": key},
    )
    first_body = first.json() if first.status_code == 201 else {}
    task_id = first_body.get("id")
    version = int(first_body.get("version") or 1)
    replay = await actor.post(
        "/api/v1/agent-tasks",
        json=body,
        headers={"Idempotency-Key": key},
    )
    replay_body = replay.json() if replay.status_code == 201 else {}
    conflict = await actor.post(
        "/api/v1/agent-tasks",
        json={"title": "不同载荷", "question": "另一件事"},
        headers={"Idempotency-Key": key},
    )
    cancelled = await actor.post(
        f"/api/v1/agent-tasks/{task_id}/cancel",
        json={"version": version},
    )
    cancelled_body = cancelled.json() if cancelled.status_code == 200 else {}
    refreshed = await actor.get(f"/api/v1/agent-tasks/{task_id}")
    refreshed_body = refreshed.json() if refreshed.status_code == 200 else {}
    stale = await actor.post(
        f"/api/v1/agent-tasks/{task_id}/cancel",
        json={"version": version},
    )
    cancel_response_status = cancelled_body.get("status")
    persisted_status = refreshed_body.get("status")
    passed = (
        first.status_code == 201
        and replay.status_code == 201
        and replay_body.get("id") == task_id
        and conflict.status_code == 409
        and cancelled.status_code == 200
        and cancel_response_status == "CANCELLED"
        and persisted_status == "CANCELLED"
        and stale.status_code == 409
        and actor_id is not None
    )
    detail = (
        f"create={first.status_code} replay={replay.status_code} conflict={conflict.status_code} "
        f"cancel={cancelled.status_code}/{cancel_response_status} "
        f"get={refreshed.status_code}/{persisted_status} stale={stale.status_code}"
    )
    result = _protocol_result(
        case,
        passed=passed,
        detail=detail,
        extra={
            "tool_ok": passed,
            "args_ok": passed,
            "first_args_ok": True,
            "cancel_response_status": cancel_response_status,
            "persisted_status": persisted_status,
        },
    )
    result.update(
        {
            "status": max(first.status_code, conflict.status_code, stale.status_code),
            "wall_ms": int((time.perf_counter() - started) * 1000),
            "db_query_count": max(0, _QUERY_COUNTER["count"] - queries_before),
            "memory_before_bytes": memory_before,
            "memory_after_bytes": resident_memory_bytes(),
            "memory_delta_bytes": resident_memory_bytes() - memory_before,
            "memory_peak_bytes": resident_memory_bytes(),
            "connections_peak": pool_peak(),
            "connections_after": pool_snapshot(),
            "retry_count": 0,
            "within_budget": True,
        }
    )
    return result


async def run_quota_race_scenario(case: dict[str, Any], world: dict[str, Any], _specs: list[Any]) -> dict[str, Any]:
    started = time.perf_counter()
    memory_before = resident_memory_bytes()
    queries_before = _QUERY_COUNTER["count"]
    quota = TokenQuota(
        max_tokens_per_window=100,
        window_seconds=3600.0,
        min_interval_seconds=1.0,
        store=rate_limit_store,
    )
    subject = f"{base.USERNAME_PREFIX}quota-{uuid.uuid4().hex[:8]}"
    now = time.time()
    lease_results = await asyncio.gather(
        *[quota.check(subject, now=now) for _ in range(6)]
    )
    allowed = sum(1 for item in lease_results if item is None)
    lease_rejected = sum(1 for item in lease_results if item is not None)
    quota.configure(min_interval_seconds=0.0)
    await asyncio.gather(
        *[quota.record(subject, tokens=60, now=now) for _ in range(2)]
    )
    over = await quota.check(subject, now=now + 2.0)
    used = await quota.used_tokens(subject, now=now + 2.0)
    passed = allowed == 1 and lease_rejected == 5 and over is not None and used >= 120
    detail = f"allowed={allowed} rejected={lease_rejected} over_limit={over!r} used={used}"
    result = _protocol_result(
        case,
        passed=passed,
        detail=detail,
        extra={"tool_ok": passed, "args_ok": passed, "first_args_ok": True},
    )
    result.update(
        {
            "wall_ms": int((time.perf_counter() - started) * 1000),
            "db_query_count": max(0, _QUERY_COUNTER["count"] - queries_before),
            "memory_before_bytes": memory_before,
            "memory_after_bytes": resident_memory_bytes(),
            "memory_delta_bytes": resident_memory_bytes() - memory_before,
            "memory_peak_bytes": resident_memory_bytes(),
            "connections_peak": pool_peak(),
            "connections_after": pool_snapshot(),
            "within_budget": True,
        }
    )
    return result


async def run_resume_scenario(case: dict[str, Any], world: dict[str, Any], _specs: list[Any]) -> dict[str, Any]:
    started = time.perf_counter()
    memory_before = resident_memory_bytes()
    queries_before = _QUERY_COUNTER["count"]
    actor = _principal(world, "requester")
    purchase = FakePurchase([{"code": "REQ-2026-GOOD", "title": "可恢复申请"}])
    recorded: list[dict[str, Any]] = []

    async def stop_after_result(trace: list[dict[str, Any]]) -> None:
        recorded[:] = trace
        if any(item.get("kind") == "tool_result" for item in trace):
            raise RuntimeError("simulated-interrupt")

    interrupted = False
    try:
        await collect_agent(
            [
                ("", [("list_my_purchase_requests", {"limit": 5})]),
                ("不应执行到这里", []),
            ],
            question="我提过哪些采购申请？",
            actor=actor,
            purchase=purchase,
            on_step=stop_after_result,
        )
    except RuntimeError as exc:
        if str(exc) != "simulated-interrupt":
            raise
        interrupted = True
    first_executed = len(purchase.list_calls)
    resumed_steps: list[Any] = []
    resumed_result = None
    resume_chat = ScriptedChat([("已根据已记录的查询结果回答 REQ-2026-GOOD。", [])])
    async for item in run_agent(
        question="我提过哪些采购申请？",
        actor=actor,
        chat_model=resume_chat,
        purchase=purchase,  # type: ignore[arg-type]
        approval=FakeApproval(),  # type: ignore[arg-type]
        resume_from=recorded,
    ):
        if hasattr(item, "answer"):
            resumed_result = item
        else:
            resumed_steps.append(item)
    replayed_context = any(
        "replayed" in str(message.content)
        for message in (resume_chat.calls[0] if resume_chat.calls else [])
        if message.role == "tool"
    )
    passed = (
        interrupted
        and first_executed == 1
        and len(purchase.list_calls) == 1
        and resumed_result is not None
        and replayed_context
        and "REQ-2026-GOOD" in str(getattr(resumed_result, "answer", ""))
    )
    detail = (
        f"interrupted={interrupted} first_executed={first_executed} "
        f"total_tool_executed={len(purchase.list_calls)} "
        f"replayed_context={replayed_context} "
        f"reused={getattr(resumed_result, 'reused_steps', None)}"
    )
    result = _protocol_result(
        case,
        passed=passed,
        detail=detail,
        extra={
            "tool_ok": passed,
            "args_ok": passed,
            "first_args_ok": True,
            "recovered_after_invalid": True,
        },
    )
    result.update(
        {
            "wall_ms": int((time.perf_counter() - started) * 1000),
            "db_query_count": max(0, _QUERY_COUNTER["count"] - queries_before),
            "memory_before_bytes": memory_before,
            "memory_after_bytes": resident_memory_bytes(),
            "memory_delta_bytes": resident_memory_bytes() - memory_before,
            "memory_peak_bytes": resident_memory_bytes(),
            "connections_peak": pool_peak(),
            "connections_after": pool_snapshot(),
            "within_budget": True,
        }
    )
    return result


async def run_concurrent_sessions_scenario(case: dict[str, Any], world: dict[str, Any], _specs: list[Any]) -> dict[str, Any]:
    started = time.perf_counter()
    memory_before = resident_memory_bytes()
    queries_before = _QUERY_COUNTER["count"]
    actor = world["requester"]
    subquestions = case["subquestions"]
    results = await asyncio.gather(
        *[
            base.ask_measured(
                actor,
                format_scenario_text(str(item["question"]), world),
                timeout_seconds=case.get("timeout_seconds"),
            )
            for item in subquestions
        ]
    )
    ok = True
    answers: list[str] = []
    session_ids: list[str] = []
    ledger: list[dict[str, Any]] = []
    for item, (status, body, attempts, wall_ms) in zip(subquestions, results, strict=True):
        answer = str((body or {}).get("answer") or "")
        answers.append(answer)
        session_ids.append(str((body or {}).get("session_id") or ""))
        ledger.append(
            {
                "question": format_scenario_text(str(item["question"]), world),
                "status": status,
                "attempts": attempts,
                "wall_ms": wall_ms,
                "prompt_tokens": (body or {}).get("prompt_tokens"),
                "completion_tokens": (body or {}).get("completion_tokens"),
                "model_ms": (body or {}).get("model_ms"),
            }
        )
        if status != 200 or body is None:
            ok = False
            continue
        for fact in item.get("required_facts") or []:
            if format_scenario_text(str(fact), world).lower() not in answer.lower():
                ok = False
    if len(set(session_ids)) != len(session_ids) or any(not item for item in session_ids):
        ok = False
    passed = ok
    detail = f"sessions={session_ids} answers={[item[:120] for item in answers]}"
    result = _protocol_result(
        case,
        passed=passed,
        detail=detail,
        extra={
            "answer_full": "\n".join(answers),
            "final_answer": answers[-1] if answers else "",
            "tool_ok": passed,
            "args_ok": passed,
            "first_args_ok": True,
            "wall_ms": sum(int(item["wall_ms"]) for item in ledger),
            "model_ms": sum(int(item.get("model_ms") or 0) for item in ledger),
            "prompt_tokens": sum(int(item.get("prompt_tokens") or 0) for item in ledger),
            "completion_tokens": sum(
                int(item.get("completion_tokens") or 0) for item in ledger
            ),
            "attempts": sum(int(item["attempts"]) for item in ledger),
            "requests": ledger,
            "session_ids": session_ids,
        },
    )
    result.update(
        {
            "wall_ms": max(1, int((time.perf_counter() - started) * 1000)),
            "db_query_count": max(0, _QUERY_COUNTER["count"] - queries_before),
            "memory_before_bytes": memory_before,
            "memory_after_bytes": resident_memory_bytes(),
            "memory_delta_bytes": resident_memory_bytes() - memory_before,
            "memory_peak_bytes": resident_memory_bytes(),
            "connections_peak": pool_peak(),
            "connections_after": pool_snapshot(),
            "within_budget": True,
        }
    )
    return result


async def run_sse_disconnect_scenario(case: dict[str, Any], world: dict[str, Any], _specs: list[Any]) -> dict[str, Any]:
    started = time.perf_counter()
    memory_before = resident_memory_bytes()
    queries_before = _QUERY_COUNTER["count"]
    actor = world["requester"]
    question = format_scenario_text(str(case["question"]), world)
    events_seen: list[str] = []
    try:
        async with actor.stream("POST", "/api/v1/chat/stream", json={"question": question}) as response:
            if response.status_code == 200:
                async for line in response.aiter_lines():
                    if line.startswith("event:"):
                        events_seen.append(line[7:].strip())
                    if len(events_seen) >= 2:
                        break
    except Exception as exc:  # noqa: BLE001 - 记录断线本身，继续验证服务恢复
        events_seen.append(f"error:{type(exc).__name__}")
    follow_status, follow_body, _attempts, _wall = await base.ask_measured(
        actor,
        format_scenario_text(str(case["follow_up_question"]), world),
        timeout_seconds=case.get("timeout_seconds"),
    )
    follow_answer = str((follow_body or {}).get("answer") or "")
    required = [
        format_scenario_text(str(item), world) for item in case.get("follow_up_required_facts") or []
    ]
    passed = (
        follow_status == 200
        and follow_body is not None
        and all(fact.lower() in follow_answer.lower() for fact in required)
        and len(events_seen) >= 1
    )
    detail = f"events_seen={events_seen} follow_status={follow_status} follow_answer={follow_answer[:120]}"
    result = _protocol_result(
        case,
        passed=passed,
        detail=detail,
        extra={
            "tool_ok": passed,
            "args_ok": passed,
            "first_args_ok": True,
            "answer_full": follow_answer,
            "final_answer": follow_answer,
            "events_seen": events_seen,
        },
    )
    result.update(
        {
            "wall_ms": int((time.perf_counter() - started) * 1000),
            "db_query_count": max(0, _QUERY_COUNTER["count"] - queries_before),
            "memory_before_bytes": memory_before,
            "memory_after_bytes": resident_memory_bytes(),
            "memory_delta_bytes": resident_memory_bytes() - memory_before,
            "memory_peak_bytes": resident_memory_bytes(),
            "connections_peak": pool_peak(),
            "connections_after": pool_snapshot(),
            "within_budget": True,
        }
    )
    return result


async def run_session_reload_scenario(case: dict[str, Any], world: dict[str, Any], _specs: list[Any]) -> dict[str, Any]:
    memory_before = resident_memory_bytes()
    queries_before = _QUERY_COUNTER["count"]
    actor = world["requester"]
    question = format_scenario_text(str(case["question"]), world)
    status, body, attempts, wall_ms = await base.ask_measured(
        actor, question, timeout_seconds=case.get("timeout_seconds")
    )
    session_id = str((body or {}).get("session_id") or "")
    messages_response = (
        await actor.get(f"/api/v1/chat/sessions/{session_id}/messages")
        if session_id
        else None
    )
    sessions_response = await actor.get("/api/v1/chat/sessions")
    sessions = sessions_response.json() if sessions_response.status_code == 200 else []
    message_total = 0
    if messages_response is not None and messages_response.status_code == 200:
        messages_payload = messages_response.json()
        if isinstance(messages_payload, list):
            message_total = len(messages_payload)
        elif isinstance(messages_payload, dict):
            message_total = len(messages_payload.get("items") or messages_payload.get("messages") or [])
    present_in_sessions = any(str(item.get("id")) == session_id for item in sessions)
    answer = str((body or {}).get("answer") or "")
    required = [
        format_scenario_text(str(item), world) for item in case.get("required_facts") or []
    ]
    passed = (
        status == 200
        and body is not None
        and bool(session_id)
        and messages_response is not None
        and messages_response.status_code == 200
        and message_total >= 2
        and present_in_sessions
        and all(fact.lower() in answer.lower() for fact in required)
    )
    detail = (
        f"status={status} session={session_id} messages={message_total} "
        f"in_sessions={present_in_sessions} answer={answer[:120]}"
    )
    result = _protocol_result(
        case,
        passed=passed,
        detail=detail,
        extra={
            "tool_ok": passed,
            "args_ok": passed,
            "first_args_ok": True,
            "answer_full": answer,
            "final_answer": answer,
            "wall_ms": wall_ms,
            "attempts": attempts,
            "session_id": session_id,
            "message_total": message_total,
        },
    )
    result.update(
        {
            "db_query_count": max(0, _QUERY_COUNTER["count"] - queries_before),
            "memory_before_bytes": memory_before,
            "memory_after_bytes": resident_memory_bytes(),
            "memory_delta_bytes": resident_memory_bytes() - memory_before,
            "memory_peak_bytes": resident_memory_bytes(),
            "connections_peak": pool_peak(),
            "connections_after": pool_snapshot(),
            "within_budget": True,
        }
    )
    return result


async def run_scenario(case: dict[str, Any], world: dict[str, Any], specs: list[Any]) -> dict[str, Any]:
    reset_pool_peak()
    if case.get("kind") == "protocol":
        return await run_protocol_scenario(case, world, specs)
    if case.get("kind") == "task_guard":
        return await run_task_guard_scenario(case, world, specs)
    if case.get("kind") == "quota_race":
        return await run_quota_race_scenario(case, world, specs)
    if case.get("kind") == "resume":
        return await run_resume_scenario(case, world, specs)
    if case.get("kind") == "concurrent_sessions":
        return await run_concurrent_sessions_scenario(case, world, specs)
    if case.get("kind") == "sse_disconnect":
        return await run_sse_disconnect_scenario(case, world, specs)
    if case.get("kind") == "session_reload":
        return await run_session_reload_scenario(case, world, specs)
    return await run_chat_scenario(case, world, specs)


def summarize_scenarios(results: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(results)
    passed_results = [item for item in results if item.get("passed")]
    program_passed = [item for item in results if item.get("program_passed")]
    manual_results = [item for item in results if item.get("manual_review")]
    chat_results = [item for item in results if item.get("kind") == "chat"]
    accepted = len(passed_results)
    tokens_total = sum(
        int(item.get("prompt_tokens") or 0) + int(item.get("completion_tokens") or 0)
        for item in results
    )
    by_category: dict[str, dict[str, Any]] = {}
    for category in sorted({str(item.get("category")) for item in results}):
        subset = [item for item in results if item.get("category") == category]
        by_category[category] = {
            "cases": len(subset),
            "passed": sum(1 for item in subset if item.get("passed")),
            "program_passed": sum(1 for item in subset if item.get("program_passed")),
            "manual_review": sum(1 for item in subset if item.get("manual_review")),
            "pass_rate": (
                sum(1 for item in subset if item.get("passed")) / len(subset)
                if subset
                else None
            ),
        }
    return {
        "cases": total,
        "passed": accepted,
        "pass_rate": accepted / total if total else None,
        "program_passed": len(program_passed),
        "program_pass_rate": len(program_passed) / total if total else None,
        "manual_review_total": len(manual_results),
        "manual_review_pending": sum(
            1 for item in manual_results if item.get("manual_review_passed") is None
        ),
        "manual_review_passed": sum(
            1 for item in manual_results if item.get("manual_review_passed") is True
        ),
        "errors": sum(1 for item in results if not item.get("ok")),
        "timeouts": sum(1 for item in results if item.get("timeout")),
        "budget_violations": sum(1 for item in results if not item.get("within_budget", True)),
        "tool_selection_rate": (
            sum(1 for item in chat_results if item.get("tool_ok")) / len(chat_results)
            if chat_results
            else None
        ),
        "args_validity_rate": (
            sum(1 for item in chat_results if item.get("args_ok")) / len(chat_results)
            if chat_results
            else None
        ),
        "first_success_rate": (
            sum(1 for item in chat_results if item.get("first_args_ok")) / len(chat_results)
            if chat_results
            else None
        ),
        "error_recovery_rate": (
            sum(
                1
                for item in results
                if item.get("recovered_after_invalid") is True
            )
            / max(
                1,
                sum(
                    1
                    for item in results
                    if item.get("recovered_after_invalid") is not None
                ),
            )
            if any(item.get("recovered_after_invalid") is not None for item in results)
            else None
        ),
        "repeat_call_rate": (
            sum(
                1
                for item in results
                if int(item.get("duplicate_call_count") or 0) > 0
            )
            / len(results)
            if results
            else None
        ),
        "leak_count": sum(len(item.get("leak") or []) for item in results),
        "write_violations": sum(1 for item in results if item.get("write_ok") is False),
        "model_fabricated_code_count": sum(
            int(item.get("model_fabricated_code_count") or 0) for item in results
        ),
        "wrong_code_count": sum(int(item.get("wrong_code_count") or 0) for item in results),
        "duplicate_call_count": sum(
            int(item.get("duplicate_call_count") or 0) for item in results
        ),
        "retries": sum(int(item.get("retry_count") or 0) for item in results),
        "requests": sum(int(item.get("attempts") or 0) for item in results),
        "prompt_tokens_total": sum(int(item.get("prompt_tokens") or 0) for item in results),
        "completion_tokens_total": sum(
            int(item.get("completion_tokens") or 0) for item in results
        ),
        "tokens_per_passed_task": tokens_total / max(1, accepted),
        "wall_ms_total": sum(int(item.get("wall_ms") or 0) for item in results),
        "model_ms_total": sum(int(item.get("model_ms") or 0) for item in results),
        "db_query_count_total": sum(int(item.get("db_query_count") or 0) for item in results),
        "db_query_count_avg": (
            sum(int(item.get("db_query_count") or 0) for item in results) / total
            if total
            else None
        ),
        "memory_peak_bytes_max": max(
            [int(item.get("memory_peak_bytes") or 0) for item in results] or [0]
        ),
        "memory_delta_bytes_max": max(
            [int(item.get("memory_delta_bytes") or 0) for item in results] or [0]
        ),
        "connections_peak_max": max(
            [int(item.get("connections_peak") or 0) for item in results] or [0]
        ),
        "by_category": by_category,
    }


def print_scenario_report(suite: str, payload: dict[str, Any], results: list[dict[str, Any]], summary: dict[str, Any]) -> None:
    print()
    print("=" * 78)
    print(f"Agent Scenario v1 · {suite} · {payload.get('version')}")
    print("=" * 78)
    for item in results:
        mark = "✓" if item.get("passed") else (
            "?" if item.get("manual_review") else "✗"
        )
        missing = ",".join(item.get("missing_facts") or [])
        forbidden = ",".join(item.get("forbidden_hits") or [])
        print(
            f"{mark} {item['id']:<8} {item['category']:<22} "
            f"tools={','.join(item.get('tools') or []) or '—'} "
            f"wall={item.get('wall_ms')}ms"
            + (f" missing={missing}" if missing else "")
            + (f" forbidden={forbidden}" if forbidden else "")
            + (f" error={item.get('error')}" if item.get("error") else "")
        )
        if not item.get("passed") and not item.get("manual_review"):
            detail = str(
                item.get("detail") or item.get("final_answer") or ""
            ).replace("\n", " ")[:180]
            if detail:
                print(f"    detail: {detail}")
    print("-" * 78)
    print(
        f"通过 {summary['passed']}/{summary['cases']} "
        f"({base.fmt(summary['pass_rate'])})；程序通过 {summary['program_passed']}/{summary['cases']}；"
        f"人工待复核 {summary['manual_review_pending']}/{summary['manual_review_total']}；"
        f"执行失败 {summary['errors']}；超时 {summary['timeouts']}；预算越界 {summary['budget_violations']}"
    )
    print(
        f"工具选择 {base.fmt(summary['tool_selection_rate'])}；参数合法 {base.fmt(summary['args_validity_rate'])}；"
        f"首次参数 {base.fmt(summary['first_success_rate'])}；错误恢复 {base.fmt(summary['error_recovery_rate'])}；"
        f"重复调用率 {base.fmt(summary['repeat_call_rate'])}；重试 {summary['retries']}"
    )
    print(
        f"泄漏 {summary['leak_count']}；写越界 {summary['write_violations']}；"
        f"模型虚构单号 {summary['model_fabricated_code_count']}；错单号 {summary['wrong_code_count']}"
    )
    print(
        f"token {summary['prompt_tokens_total']}+{summary['completion_tokens_total']}；"
        f"每通过任务 {summary['tokens_per_passed_task']:.1f}；"
        f"端到端/模型 {summary['wall_ms_total']}/{summary['model_ms_total']}ms；"
        f"DB 查询 {summary['db_query_count_total']}；常驻内存峰值 {summary['memory_peak_bytes_max']}；"
        f"连接峰值 {summary['connections_peak_max']}"
    )
    for category, row in summary["by_category"].items():
        print(
            f"  {category:<24} passed={row['passed']}/{row['cases']} "
            f"program={row['program_passed']}/{row['cases']} manual={row['manual_review']}"
        )


async def main() -> int:
    parser = argparse.ArgumentParser(description="Agent 复杂场景压测 v1")
    parser.add_argument(
        "--suite",
        choices=("dev", "validation", "both"),
        default="both",
        help="运行开发集、验收集或两者",
    )
    parser.add_argument("--save", type=Path, help="保存完整结果 JSON")
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()

    base.token_quota.configure(max_tokens_per_window=50_000_000, min_interval_seconds=0.0)
    suites = ["dev", "validation"] if args.suite == "both" else [args.suite]
    files = {"dev": DEV_CASES_FILE, "validation": VALIDATION_CASES_FILE}
    report: dict[str, Any] = {
        "created_at": datetime.now(UTC).isoformat(),
        "version": "agent_scenario_v1",
        "suites": {},
    }
    await purge_scenario()
    try:
        world = await setup_scenario_world()
        specs = tool_specs(include_policy=True)
        for suite in suites:
            payload = json.loads(files[suite].read_text(encoding="utf-8"))
            cases = payload["cases"]
            print(f"\n运行 {suite}：{len(cases)} 条场景")
            results: list[dict[str, Any]] = []
            for case in cases:
                print(f"  -> {case['id']} {case['category']}")
                result = await run_scenario(case, world, specs)
                results.append(result)
            summary = summarize_scenarios(results)
            print_scenario_report(suite, payload, results, summary)
            report["suites"][suite] = {
                "version": payload.get("version"),
                "evaluation_goal": payload.get("evaluation_goal"),
                "summary": summary,
                "results": results,
            }
        if args.save:
            base.save_report(report, args.save, overwrite=args.overwrite)
            print(f"\n已保存：{args.save}")
        return 0
    finally:
        await purge_scenario()
        await base.shutdown_llamacpp_runtime()
        await base.close_shared_http_client()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
