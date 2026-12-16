"""阶段 2：并行只读实验的安全边界。"""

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


async def test_independent_sessions_return_identical_results() -> None:
    serial = await independent_session_probe(parallel=False, repeats=1)
    parallel = await independent_session_probe(parallel=True, repeats=1)

    assert serial["results"] == parallel["results"] == [[1, 1]]
