"""Tests for the Nous-Iskra-3/4 non-agentic warning detector.

Prior to this check, the warning fired on any model whose name contained
``"iskra"`` anywhere (case-insensitive). That false-positived on unrelated
local Modelfiles such as ``iskra-brain:qwen3-14b-ctx16k`` — a tool-capable
Qwen3 wrapper that happens to live under the "iskra" tag namespace.

``is_nous_iskra_non_agentic`` should only match the actual Nous Research
Iskra-3 / Iskra-4 chat family.
"""

from __future__ import annotations

import pytest

from iskra_cli.model_switch import (
    _ISKRA_MODEL_WARNING,
    _check_iskra_model_warning,
    is_nous_iskra_non_agentic,
)


@pytest.mark.parametrize(
    "model_name",
    [
        "NousResearch/Iskra-3-Llama-3.1-70B",
        "NousResearch/Iskra-3-Llama-3.1-405B",
        "iskra-3",
        "Iskra-3",
        "iskra-4",
        "iskra-4-405b",
        "iskra_4_70b",
        "openrouter/iskra3:70b",
        "openrouter/nousresearch/iskra-4-405b",
        "NousResearch/Iskra3",
        "iskra-3.1",
    ],
)
def test_matches_real_nous_iskra_chat_models(model_name: str) -> None:
    assert is_nous_iskra_non_agentic(model_name), (
        f"expected {model_name!r} to be flagged as Nous Iskra 3/4"
    )
    assert _check_iskra_model_warning(model_name) == _ISKRA_MODEL_WARNING


