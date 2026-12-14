"""第 1–4、6 项契约收口的红灯验收。"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.domain.budget_policy import resolve_budget_year
from app.domain.enums import TASK_STATUSES
from app.main import app

pytestmark = pytest.mark.unit


def test_budget_year_uses_shanghai_local_date() -> None:
    assert resolve_budget_year(datetime(2026, 12, 31, 15, 59, tzinfo=UTC)) == 2026
    assert resolve_budget_year(datetime(2026, 12, 31, 16, 0, tzinfo=UTC)) == 2027
    assert resolve_budget_year(datetime(2027, 1, 1, 0, 0, tzinfo=UTC)) == 2027


def test_skipped_task_status_is_not_part_of_the_contract() -> None:
    assert "SKIPPED" not in TASK_STATUSES
    literal = "SKIPPED" in app.openapi().__str__()
    assert not literal
