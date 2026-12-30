"""Agent 运行状态与断点复用的纯函数测试（M12++）。

============================ 为什么这批必须有 ============================
`domain/agent_run.py` 判的是"**这一步跑过了吗**"。它判错**不会报错**，
只会让 Agent **拿着上一次的数据回答这一次的问题** —— 也就是"串味的依据"。
那比"重新查一次"危险得多，而且从输出上完全看不出来。

所以这里逐条钉住四件事：

    ① 步数怎么数（只数 `tool_call`，不数 `tool_result`）
    ② 工具名不同**必须不复用**（防串味 —— 这是本文件最重要的一条）
    ③ 没记录过就正常执行（别把"首次跑"当成"分叉"）
    ④ 什么算"卡住的 RUNNING"

全部是纯函数，毫秒级，不碰数据库也不碰模型。
"""

from __future__ import annotations

import uuid

import pytest

from app.application.coordinators.knowledge import KnowledgeCoordinator
from app.domain.agent_run import (
    RUN_FINISHED,
    RUN_INTERRUPTED,
    RUN_RUNNING,
    is_stale,
    next_step_index,
    recorded_result_for,
    recorded_sources_for,
    should_reuse,
)
from app.errors import ConflictError

#: 纯函数档：不连数据库、不调模型，毫秒级（`pytest` 默认只跑这一档）
pytestmark = pytest.mark.unit


def _call(tool: str, detail: str, call_id: str = "c1", arguments: str = "{}") -> list[dict]:
    """造一对 `tool_call` + `tool_result` 记录。"""
    return [
        {
            "round": 1,
            "kind": "tool_call",
            "detail": f"调用 {tool}",
            "call_id": call_id,
            "tool": tool,
            "arguments": arguments,
        },
        {"round": 1, "kind": "tool_result", "detail": detail, "call_id": None, "tool": None,
         "arguments": None},
    ]


# ------------------------------------------------------------------ ① 步数怎么数


def test_step_index_counts_only_tool_calls() -> None:
    """`tool_result` **不算**一步 —— 它总是紧跟 `tool_call`、成对出现。

    两个都数会让下标翻倍，而"第几步"在人的理解里就是"调了几次工具"。
    """
    assert next_step_index([]) == 0
    assert next_step_index(_call("list_my_purchase_requests", "列出申请 3/3 条")) == 1
    assert (
        next_step_index(
            _call("list_my_purchase_requests", "列出申请 3/3 条")
            + _call("get_purchase_request", "查到 1 条", call_id="c2")
        )
        == 2
    )


def test_step_index_ignores_guard_and_answer_steps() -> None:
    """护栏步（`guard`）与回答步不算工具调用，不该让下标前进。"""
    recorded = [
        {"round": 1, "kind": "guard", "detail": "超过总耗时上限", "tool": None},
        *_call("list_my_purchase_requests", "列出申请 3/3 条"),
        {"round": 2, "kind": "answer", "detail": "回答", "tool": None},
    ]
    assert next_step_index(recorded) == 1


# ------------------------------------------------------------------ ② 防串味（最重要）


def test_different_tool_at_same_index_must_not_be_reused() -> None:
    """**同一步序、不同工具 → 绝不复用。**

    这是本文件最重要的一条。若只按步序判重，模型这次在第 1 步调了另一个工具，
    我们会把**上一个工具的结果**喂给它 —— 它就会拿 A 的数据回答 B 的问题，
    而且不报错。表现是"答案莫名其妙对不上问题"，极难归因。
    """
    recorded = _call("list_my_purchase_requests", "列出申请 3/3 条")
    decision = should_reuse(recorded, step_index=0, tool="list_my_todo")
    assert decision.reuse is False
    assert decision.detail is None
    assert "list_my_purchase_requests" in decision.reason
    assert "list_my_todo" in decision.reason


def test_recorded_result_for_returns_none_when_tool_differs() -> None:
    recorded = _call("list_my_purchase_requests", "列出申请 3/3 条")
    assert (
        recorded_result_for(recorded, step_index=0, tool="list_my_purchase_requests")
        == "列出申请 3/3 条"
    )
    assert recorded_result_for(recorded, step_index=0, tool="list_my_todo") is None


# ------------------------------------------------------------------ ③ 首次执行


def test_unrecorded_step_executes_normally() -> None:
    """没记录过 = 正常的首次执行，**不是**分叉（两者要能区分）。"""
    decision = should_reuse([], step_index=0, tool="list_my_purchase_requests")
    assert decision.reuse is False
    assert "还没跑过" in decision.reason


def test_step_beyond_recorded_executes_normally() -> None:
    """已经记了 2 步，模型现在要调第 3 步 → 正常执行（续跑的正常路径）。"""
    recorded = _call("a_tool", "结果 A") + _call("b_tool", "结果 B", call_id="c2")
    decision = should_reuse(recorded, step_index=2, tool="c_tool")
    assert decision.reuse is False
    assert "还没跑过" in decision.reason


def test_same_tool_at_recorded_index_is_reused() -> None:
    """记录过、工具也对得上 → **复用，不重新执行**。"""
    recorded = _call("list_my_purchase_requests", "列出申请 3/3 条")
    decision = should_reuse(recorded, step_index=0, tool="list_my_purchase_requests")
    assert decision.reuse is True
    assert decision.detail == "列出申请 3/3 条"


def test_reuse_picks_the_right_step_among_several() -> None:
    """多步时按**下标**取对应那一步的结果，不能拿错。"""
    recorded = _call("a_tool", "结果 A") + _call("b_tool", "结果 B", call_id="c2")
    assert should_reuse(recorded, step_index=0, tool="a_tool").detail == "结果 A"
    assert should_reuse(recorded, step_index=1, tool="b_tool").detail == "结果 B"


def test_call_without_result_is_not_reused() -> None:
    """只有 `tool_call`、没有配对的 `tool_result` → 不能复用。

    这正是"进程在工具执行到一半被杀"留下的形状：那一步**没跑完**，
    必须重新执行。把它当成"跑过了"会让 Agent 拿到一个空结果，
    而它会基于空结果继续推理 —— 又是一次静默的错误依据。
    """
    orphan = [
        {
            "round": 1,
            "kind": "tool_call",
            "detail": "调用 list_my_purchase_requests",
            "call_id": "c1",
            "tool": "list_my_purchase_requests",
            "arguments": "{}",
        }
    ]
    decision = should_reuse(orphan, step_index=0, tool="list_my_purchase_requests")
    assert decision.reuse is False
    assert recorded_result_for(orphan, step_index=0, tool="list_my_purchase_requests") is None


# ------------------------------------------- ③.5 复用时**来源也要跟着回来**


def _call_with_sources(tool: str, detail: str, sources: list[dict]) -> list[dict]:
    """一对带 `sources` 的记录（`search_policy` 才会产出来源）。"""
    pair = _call(tool, detail)
    pair[1]["sources"] = sources
    return pair


def test_reuse_brings_back_the_recorded_sources() -> None:
    """复用时必须把**上次查到的制度片段**一起还回来。

    ⚠️ 漏了它不会报错：回答里的 `[6]` 还在，但最终 `sources` 里没有第 6 片 ——
    用户看到一条引用、点不到出处，而所有校验都是绿的。
    """
    sources = [
        {"number": 6, "chunk_id": "chunk-a", "doc_title": "紧急采购办法", "content": "五个工作日"},
        {"number": 7, "chunk_id": "chunk-b", "doc_title": "供应商管理办法", "content": "三家比价"},
    ]
    recorded = _call_with_sources("search_policy", "查制度 2 片", sources)
    decision = should_reuse(recorded, step_index=0, tool="search_policy")
    assert decision.reuse is True
    assert decision.sources == sources


def test_sources_are_not_taken_from_a_different_tool() -> None:
    """工具名对不上时**来源也不能复用** —— 与"结果不能复用"同一条判据。

    否则会拿 A 的制度片段当 B 的依据，而编号依然对得上（串味的最坏形态）。
    """
    recorded = _call_with_sources("search_policy", "查制度 1 片", [{"number": 6}])
    assert recorded_sources_for(recorded, step_index=0, tool="list_my_purchase_requests") is None
    assert recorded_sources_for(recorded, step_index=0, tool="search_policy") == [{"number": 6}]


def test_no_sources_key_yields_none() -> None:
    """老记录没有 `sources` 字段（加这个功能之前落库的）→ 返回 None，不抛。"""
    assert recorded_sources_for(_call("a_tool", "结果"), step_index=0, tool="a_tool") is None



# ------------------------------------------------------------------ ④ 卡住的 RUNNING


def test_running_within_threshold_is_not_stale() -> None:
    """刚开跑的 RUNNING **不是**残留 —— 误判它会让两个进程同时续跑同一次运行。"""
    assert is_stale(status=RUN_RUNNING, age_seconds=5, stale_after_seconds=600) is False
    assert is_stale(status=RUN_RUNNING, age_seconds=599, stale_after_seconds=600) is False


def test_running_beyond_threshold_is_stale() -> None:
    assert is_stale(status=RUN_RUNNING, age_seconds=601, stale_after_seconds=600) is True


def test_finished_and_interrupted_are_never_stale() -> None:
    """终态与"已经中断"都不该被 sweep 再动一次。"""
    for status in (RUN_FINISHED, RUN_INTERRUPTED):
        assert is_stale(status=status, age_seconds=99999, stale_after_seconds=1) is False


# ---------------------------------------------------------------- ④.5 续跑抢锁


class _ResumeRepo:
    def __init__(self) -> None:
        self.run_id = uuid.uuid4()
        self.actor_id = uuid.uuid4()
        self.yielded = False

    async def sweep_stale_running(self) -> int:
        return 0

    async def get(self, run_id: uuid.UUID):
        from types import SimpleNamespace

        assert run_id == self.run_id
        return SimpleNamespace(
            id=self.run_id,
            actor_id=self.actor_id,
            status=RUN_INTERRUPTED,
            trace=[],
        )

    async def mark_running(self, *, run_id: uuid.UUID) -> None:
        assert run_id == self.run_id
        return None


class _Uow:
    async def commit(self) -> None:
        return None


async def test_resume_stops_when_mark_running_loses_the_claim() -> None:
    coordinator = object.__new__(KnowledgeCoordinator)
    repo = _ResumeRepo()
    coordinator._run_repo = repo  # type: ignore[attr-defined]
    coordinator._uow = _Uow()  # type: ignore[attr-defined]

    with pytest.raises(ConflictError, match="已被其他请求接续"):
        async with coordinator._agent_run(
            session_id=uuid.uuid4(),
            actor_id=repo.actor_id,
            question="继续",
            run_id=repo.run_id,
            prompt_version="v1",
        ):
            repo.yielded = True
    assert repo.yielded is False


# ---------------------------------------------------------------- ⑤ 客户端断开即标中断（2C.9 / #38）


class _InterruptRepo:
    def __init__(self, *, fail_interrupt: bool = False) -> None:
        self.run_id = uuid.uuid4()
        self.interrupted_calls: list[tuple[uuid.UUID, int]] = []
        self.fail_interrupt = fail_interrupt

    async def sweep_stale_running(self) -> int:
        return 0

    async def start(
        self,
        *,
        session_id: uuid.UUID,
        actor_id: uuid.UUID,
        question: str,
        prompt_version: str,
    ):
        from types import SimpleNamespace

        return SimpleNamespace(id=self.run_id, version=1)

    async def mark_interrupted(
        self, *, run_id: uuid.UUID, reason: str, expected_version: int
    ) -> bool:
        if self.fail_interrupt:
            raise RuntimeError("连接已断")
        self.interrupted_calls.append((run_id, expected_version))
        return True

    async def save_trace(
        self, *, run_id: uuid.UUID, trace: list, expected_version: int
    ) -> bool:
        return True


class _CountingUow:
    def __init__(self) -> None:
        self.commits = 0

    async def commit(self) -> None:
        self.commits += 1


async def test_client_disconnect_marks_run_interrupted_and_commits() -> None:
    """SSE 提前关闭（GeneratorExit）时当场标 INTERRUPTED 并提交，不等 sweep。"""
    coordinator = object.__new__(KnowledgeCoordinator)
    repo = _InterruptRepo()
    uow = _CountingUow()
    coordinator._run_repo = repo  # type: ignore[attr-defined]
    coordinator._uow = uow  # type: ignore[attr-defined]

    async def stream():
        async with coordinator._agent_run(
            session_id=uuid.uuid4(),
            actor_id=uuid.uuid4(),
            question="我有哪些申请？",
            run_id=None,
            prompt_version="v1",
        ) as (this_run_id, _recorded, _checkpoint, _version):
            yield ("run", {"agent_run_id": str(this_run_id)})
            yield ("delta", {"text": "半截"})

    gen = stream()
    first = await gen.__anext__()
    assert first == ("run", {"agent_run_id": str(repo.run_id)})
    await gen.aclose()

    assert repo.interrupted_calls == [(repo.run_id, 1)]
    # start 一次 + mark_interrupted 一次
    assert uow.commits == 2


async def test_client_disconnect_swallows_interrupt_error() -> None:
    """关闭路径标中断失败时不抛二次异常，留给 sweep 兜底。"""
    coordinator = object.__new__(KnowledgeCoordinator)
    repo = _InterruptRepo(fail_interrupt=True)
    uow = _CountingUow()
    coordinator._run_repo = repo  # type: ignore[attr-defined]
    coordinator._uow = uow  # type: ignore[attr-defined]

    async def stream():
        async with coordinator._agent_run(
            session_id=uuid.uuid4(),
            actor_id=uuid.uuid4(),
            question="我有哪些申请？",
            run_id=None,
            prompt_version="v1",
        ) as (this_run_id, _recorded, _checkpoint, _version):
            yield ("run", {"agent_run_id": str(this_run_id)})

    gen = stream()
    await gen.__anext__()
    await gen.aclose()

    assert repo.interrupted_calls == []
    assert uow.commits == 1


async def test_answer_with_agent_emits_run_event_before_steps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_answer_with_agent` 在步骤开始前先推 `event: run`，前端停止时才有 run_id 可接续。"""
    from types import SimpleNamespace

    from app.application.agent import AgentResult, AgentStep
    from app.application.coordinators.knowledge import agent_answer as aa_mod
    from app.domain.grounded_answer import GroundingDecision

    coordinator = object.__new__(KnowledgeCoordinator)
    repo = _InterruptRepo()
    uow = _CountingUow()
    coordinator._run_repo = repo  # type: ignore[attr-defined]
    coordinator._uow = uow  # type: ignore[attr-defined]
    coordinator._purchase = object()  # type: ignore[attr-defined]
    coordinator._approval = object()  # type: ignore[attr-defined]
    coordinator._chat = object()  # type: ignore[attr-defined]

    async def _fake_trace(**_kwargs):
        return []

    async def _fake_history(**_kwargs):
        return []

    async def _fake_finish_run(**_kwargs):
        return None

    async def _fake_finish(_prepared, **_kwargs):
        return {
            "message_id": "msg-1",
            "citation_problems": [],
            "support_problems": [],
            "support_rate": None,
            "sources": [],
            "prompt_tokens": None,
            "completion_tokens": None,
            "estimated_cost_micros": None,
            "used_model": True,
            "reason": "ok",
            "resource_usage": {},
        }

    coordinator._followup_resume_trace = _fake_trace  # type: ignore[attr-defined]
    coordinator._recent_history = _fake_history  # type: ignore[attr-defined]
    coordinator._policy_searcher = lambda _p, extra: None  # type: ignore[attr-defined]
    coordinator._finish_run = _fake_finish_run  # type: ignore[attr-defined]
    coordinator._absorb_agent_sources = lambda _p, _r: None  # type: ignore[attr-defined]
    coordinator._finish = _fake_finish  # type: ignore[attr-defined]

    async def _fake_run_agent(**_kwargs):
        yield AgentStep(round_no=1, kind="tool_call", detail="正在查", call=None)
        yield AgentResult(
            answer="完成",
            rounds=1,
            stop_reason="answered",
            usage=None,
            reused_steps=0,
            sources=[],
            resource_usage={},
            context_version="v1",
        )

    monkeypatch.setattr(aa_mod, "run_agent", _fake_run_agent)

    prepared = {
        "actor": SimpleNamespace(id=uuid.uuid4()),
        "session": SimpleNamespace(id=uuid.uuid4()),
        "sources": [],
        "decision": GroundingDecision(use_model=False, fallback_answer="无", reason="无"),
    }
    events = [
        event
        async for event in coordinator._answer_with_agent(
            prepared, question="我有哪些申请？", model_started=0.0
        )
    ]
    assert events[0] == ("run", {"agent_run_id": str(repo.run_id)})
    assert events[1][0] == "step"
    assert events[-1][0] == "done"
    assert events[-1][1]["agent_run_id"] == str(repo.run_id)

