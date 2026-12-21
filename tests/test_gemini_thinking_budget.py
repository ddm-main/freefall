"""Thinking counts against maxOutputTokens on the Gemini API.

Measured 2026-12-16: gemini-4-hydrogen at thinkingLevel low spent 53 to 183
thinking tokens on one planner turn, and with maxOutputTokens 60 it returned
no text (finishReason MAX_TOKENS). A model that may think gets headroom on top
of the turn's max_tokens; minimal or a zero budget gets none.
"""

from __future__ import annotations

from freefall.providers.base import Message
from freefall.providers.gemini import (
    MAX_OUTPUT_CAP,
    THINKING_HEADROOM,
    build_payload,
    default_thinking,
    output_budget,
)
from freefall.providers.gemini_computer_use import build_payload as cu_payload


def budget(model: str, max_tokens: int = 600) -> int:
    payload = build_payload([Message("user", "go")], [], max_tokens, default_thinking(model))
    return payload["generationConfig"]["maxOutputTokens"]


def test_models_that_think_get_headroom():
    # Gemini 4 and 3.8 Flash think at "low" at least.
    for model in ("gemini-4-neon", "gemini-4-hydrogen", "gemini-3.8-flash"):
        assert default_thinking(model) == {"thinkingLevel": "low"}
        assert budget(model) == 600 + THINKING_HEADROOM
    # No thinking config: the model's own default, which may think.
    assert budget("gemini-robotics-er-2-preview") == 600 + THINKING_HEADROOM


def test_models_that_do_not_think_keep_max_tokens():
    assert default_thinking("gemini-3.1-flash-lite") == {"thinkingLevel": "minimal"}
    assert budget("gemini-3.1-flash-lite") == 600
    assert budget("gemini-3.5-flash-lite") == 600
    assert budget("gemini-2.5-flash") == 600  # thinkingBudget 0


def test_budget_is_capped_and_never_below_max_tokens():
    assert output_budget(MAX_OUTPUT_CAP - 10, {"thinkingLevel": "low"}) == MAX_OUTPUT_CAP
    assert output_budget(MAX_OUTPUT_CAP + 100, None) == MAX_OUTPUT_CAP + 100


def test_computer_use_gets_the_same_room():
    msgs = [Message("user", "go")]
    assert cu_payload(msgs, [], max_tokens=800, thinking_level="low")["generationConfig"]["maxOutputTokens"] == 2848
    assert cu_payload(msgs, [], max_tokens=800, thinking_level="minimal")["generationConfig"]["maxOutputTokens"] == 800
