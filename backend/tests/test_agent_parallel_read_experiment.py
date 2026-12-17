"""阶段 2：并行只读实验的安全边界。"""

import asyncio

import pytest

from scripts.agent_parallel_read_experiment import (
    independent_session_probe,
    shared_session_probe,
)

pytestmark = pytest.mark.integration


async def test_shared_async_session_rejects_concurrent_reads() -> None:
    result = await shared_session_probe()

    assert result["completed"] is False
    assert result["error_type"] == "InvalidRequestError"


async def test_shared_session_probe_waits_for_failed_gather_to_settle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """失败分支不得在并发任务完成前关闭共享 AsyncSession。"""

    import sqlalchemy.exc

    events: list[str] = []
    second_started = asyncio.Event()
    execute_calls = 0

    class FakeSession:
        async def execute(self, statement: object) -> int:
            nonlocal execute_calls
            execute_calls += 1
            if execute_calls == 1:
                try:
                    await second_started.wait()
                    await asyncio.sleep(0.05)
                    return 1
                except asyncio.CancelledError:
                    events.append("cancelled")
                    raise
            events.append("second_failed")
            second_started.set()
            raise sqlalchemy.exc.InvalidRequestError("shared session")

        async def rollback(self) -> None:
            events.append("rollback")

        async def close(self) -> None:
            events.append("close")

    monkeypatch.setattr(
        "scripts.agent_parallel_read_experiment.SessionFactory", FakeSession
    )
    result = await shared_session_probe()

    assert result["completed"] is False
    assert result["error_type"] == "InvalidRequestError"
    assert events == ["second_failed", "cancelled", "rollback", "close"]


async def test_independent_sessions_return_identical_results() -> None:
    serial = await independent_session_probe(parallel=False, repeats=1)
    parallel = await independent_session_probe(parallel=True, repeats=1)

    assert serial["results"] == parallel["results"] == [[1, 1]]
