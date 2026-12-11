"""阶段 4：Agent v4 实验提示只作用于显式选择，不改 V1 默认。"""

import pytest

from app.domain.prompts import (
    DEFAULT_PROMPT_VERSIONS,
    PROMPT_VERSIONS,
    get_prompt,
    reset_prompt_version,
    select_prompt,
    set_prompt_version_override,
)

pytestmark = pytest.mark.unit


def test_v4_is_an_explicit_experiment_and_v1_stays_default() -> None:
    assert "v4" in PROMPT_VERSIONS
    assert DEFAULT_PROMPT_VERSIONS["agent"] == "v1"
    assert get_prompt("agent", "v4").version == "v4"


def test_v4_requires_deterministic_readiness_and_explicit_ranges() -> None:
    text = get_prompt("agent", "v4").text

    assert "draft_readiness" in text
    assert "allow_create" in text
    assert "missing_fields" in text
    assert "allowed_arguments" in text
    assert "不得把 limit=1000 静默改成 20" in text


def test_select_prompt_respects_v4_override_then_resets() -> None:
    token = set_prompt_version_override("v4")
    try:
        assert select_prompt("agent").version == "v4"
    finally:
        reset_prompt_version(token)
    assert select_prompt("agent").version == "v1"


def test_global_v4_override_has_compatible_grounded_answer() -> None:
    token = set_prompt_version_override("v4")
    try:
        assert select_prompt("grounded_answer").version == "v4"
    finally:
        reset_prompt_version(token)
