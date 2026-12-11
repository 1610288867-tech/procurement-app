"""审批边界不得跨 HTTP 模块装配投影依赖。"""

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit


def test_approval_boundary_has_no_http_policy_assembly_dependency() -> None:
    source = (
        Path(__file__).parents[1]
        / "app"
        / "boundaries"
        / "http"
        / "approvals.py"
    ).read_text(encoding="utf-8")
    imports = [
        node.module or ""
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ImportFrom)
    ]

    assert not any(module.startswith("app.boundaries.http.policy") for module in imports), (
        "审批 HTTP 装配应来自 infrastructure 组合根，而不是另一个 HTTP 模块"
    )
