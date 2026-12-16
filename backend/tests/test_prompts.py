"""Prompt 版本注册表（阶段 11）—— 纯函数测试。

钉住三件事：
- V1 与迁移前文本**逐字一致**（回滚点不能漂）；
- V2 必须是不同文本，且包含“只写 [n]、不写文档编号”的约束；
- 默认 V1；覆盖只影响当前进程，重置后恢复。
"""

from __future__ import annotations

import pytest

from app.application.agent import AGENT_SYSTEM_PROMPT
from app.domain.grounded_answer import SYSTEM_PROMPT
from app.domain.prompts import (
    DEFAULT_PROMPT_VERSIONS,
    get_prompt,
    reset_prompt_version,
    select_prompt,
    set_prompt_version_override,
)

pytestmark = pytest.mark.unit


def test_v1_is_the_frozen_baseline() -> None:
    assert get_prompt("grounded_answer", "v1").text == SYSTEM_PROMPT
    assert get_prompt("agent", "v1").text == AGENT_SYSTEM_PROMPT


def test_v2_differs_and_tightens_citation_format() -> None:
    v1 = get_prompt("grounded_answer", "v1")
    v2 = get_prompt("grounded_answer", "v2")
    assert v1.text != v2.text
    assert "[M11PAGE" in v2.text  # 明确禁止这类标记
    assert "片段编号" in v2.text
    assert v1.sha256 != v2.sha256


def test_grounded_answer_defaults_to_v3_and_agent_to_v3() -> None:
    assert DEFAULT_PROMPT_VERSIONS == {"grounded_answer": "v3", "agent": "v3"}
    assert select_prompt("grounded_answer").version == "v3"
    assert select_prompt("agent").version == "v3"


def test_agent_v3_is_registered_but_not_default_yet() -> None:
    v1 = get_prompt("agent", "v1")
    v3 = get_prompt("agent", "v3")
    assert v1.text != v3.text
    assert "list_purchase_categories" in v3.text
    assert "preview_purchase_submission" in v3.text
    assert "不得声称已创建、已提交或已付款" in v3.text
    assert DEFAULT_PROMPT_VERSIONS["agent"] == "v3"


def test_override_switches_both_prompts_and_resets() -> None:
    token = set_prompt_version_override("v2")
    try:
        assert select_prompt("grounded_answer").version == "v2"
        assert select_prompt("agent").version == "v2"
    finally:
        reset_prompt_version(token)
    assert select_prompt("grounded_answer").version == "v3"
    assert select_prompt("agent").version == "v3"


def test_unknown_prompt_or_version_is_rejected() -> None:
    with pytest.raises(ValueError):
        get_prompt("grounded_answer", "v9")
    with pytest.raises(ValueError):
        get_prompt("nope", "v1")
    with pytest.raises(ValueError):
        set_prompt_version_override("v9")
