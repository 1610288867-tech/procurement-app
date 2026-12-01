from __future__ import annotations

import pytest

from app.mcp_server import _exposed_specs

pytestmark = pytest.mark.unit


def test_new_agent_only_tools_are_not_exposed_over_mcp() -> None:
    names = {spec.name for spec in _exposed_specs()}
    assert "list_purchase_categories" not in names
    assert "preview_purchase_submission" not in names
    assert "create_purchase_draft" not in names
