"""`resolve_clause_history` 的纯逻辑单测 —— 提交建链与品类策略保存共用的解析。

口径（与 NOW.md B 组④一致）：

    声明了 `clause_version` → 该 (key, version) 必须存在；
    没声明 → 必须有**现行生效版**，自动锚到它。

"未声明版本"这条路径此前必 422（快照表只装显式锚点，自动解析出的
(key, 现行版) 查不到）—— 口径说该过的路径过不去，且无用例、回归抓不到。
这里把两条路径都钉死。
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from app.application.coordinators.approval import resolve_clause_history
from app.errors import BusinessError

pytestmark = pytest.mark.unit


def _record(key: str, version: int) -> SimpleNamespace:
    return SimpleNamespace(
        id=f"id-{key}-v{version}",
        clause_key=key,
        version=version,
        requirement="要求原文",
        source_quote="出处引文",
        condition={},
        required_roles=[],
        effective_from=date(2026, 1, 1),
        effective_to=None,
    )


class _StubClauses:
    """条款仓库端口的最小桩：按预设返回锚点与现行版。"""

    def __init__(self, anchors: list, active: list) -> None:
        self._anchors = anchors
        self._active = active

    async def list_for_anchors(self, pairs):
        return [r for r in self._anchors if (r.clause_key, r.version) in set(pairs)]

    async def list_active(self):
        return self._active


POLICY_DECLARED = {
    "steps": [
        {
            "order": 10,
            "role": "DEPT_MANAGER",
            "when": {"gte": ["amount_fen", 0]},
            "clause_key": "k1",
            "clause_version": 2,
        }
    ]
}
POLICY_UNDECLARED = {
    "steps": [
        {
            "order": 10,
            "role": "DEPT_MANAGER",
            "when": {"gte": ["amount_fen", 0]},
            "clause_key": "k1",
        }
    ]
}


async def test_declared_version_that_exists_passes() -> None:
    enriched, snapshots = await resolve_clause_history(
        _StubClauses(anchors=[_record("k1", 2)], active=[_record("k1", 3)]),
        POLICY_DECLARED,
    )
    assert snapshots[0]["version"] == 2  # 锚定历史版本，不是现行版
    assert enriched["steps"][0]["clause_version"] == 2


async def test_undeclared_version_resolves_to_active_instead_of_422() -> None:
    """未声明版本 + 现行版存在 → 自动锚到现行版（此前必 422 的路径）。"""
    enriched, snapshots = await resolve_clause_history(
        _StubClauses(anchors=[], active=[_record("k1", 3)]),
        POLICY_UNDECLARED,
    )
    assert snapshots[0]["version"] == 3
    assert enriched["steps"][0]["clause_version"] == 3  # 补上解析出的版本


async def test_undeclared_version_without_active_is_422() -> None:
    """未声明版本且没有现行版 → 422（口径本身要求的拒绝）。"""
    with pytest.raises(BusinessError) as excinfo:
        await resolve_clause_history(
            _StubClauses(anchors=[], active=[]), POLICY_UNDECLARED
        )
    assert excinfo.value.code == "CLAUSE_ANCHOR_NOT_FOUND"


async def test_declared_version_that_missing_is_422() -> None:
    """声明了版本但该版本不存在 → 422（锚定历史版本必须真实存在）。"""
    with pytest.raises(BusinessError) as excinfo:
        await resolve_clause_history(
            _StubClauses(anchors=[], active=[_record("k1", 3)]), POLICY_DECLARED
        )
    assert excinfo.value.code == "CLAUSE_ANCHOR_NOT_FOUND"
