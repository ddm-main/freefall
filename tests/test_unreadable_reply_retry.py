"""A reply the model server cannot read is planned once more (public #1060).

Ollama runs its Qwen tool-call parser over every reply, even when Freefall
sends no tools. When the model starts a line that looks like `<tool_call>`
XML, Ollama ends the stream with an error event such as "XML syntax error on
line 3: unexpected EOF", and the task used to stop there. Nothing of that
turn ran, so the brain now plans the same turn once more with a note to
answer in plain command lines. Never twice for one turn, never after a line
of the turn went out, and never for any other provider error. Offline: a
fake provider, a recording input backend, no model or real input.
"""

import asyncio

from freefall.decide.fake import FakeDecider
from freefall.providers.base import ProviderError, unreadable_reply
from freefall.providers.fake import FakeProvider
from test_brain import _clicks, _live

# What providers/openai_compatible.py raises on Ollama's error event.
PARSE = "ollama error: XML syntax error on line 3: unexpected EOF"


class Planner(FakeProvider):
    """Plays one reply per call: a string is streamed, an exception is raised
    after the lines before it (a list: lines, then the error)."""

    def __init__(self, *replies):
        super().__init__()
        self.replies = list(replies)

    async def stream(self, messages, **kw):
        self.calls.append({"messages": messages, "images": 0})
        reply = self.replies.pop(0) if self.replies else 'done "nothing left"\n'
        parts = reply if isinstance(reply, list) else [reply]
        for part in parts:
            if isinstance(part, BaseException):
                raise part
            yield part


def run(*replies, max_turns=4):
    brain, _, backend, _ = _live(
        "", decider=FakeDecider({"risk": 0, "step_done": 0.99}), max_turns=max_turns, early_done_threshold=None
    )
    brain.provider = Planner(*replies)
    result = asyncio.run(brain.run("open the report"))
    return result, brain.provider, backend


def turn_of(call) -> str:
    """The "Turn N of M" the planner was told in that call."""
    text = call["messages"][1].content
    return text[text.rindex("Turn ") :].split(".")[0]


def test_the_parse_error_is_recognised_and_nothing_else_is():
    assert unreadable_reply(ProviderError(PARSE))
    assert unreadable_reply(ProviderError("ollama error: qwen tool call parsing failed"))
    assert not unreadable_reply(ProviderError("HTTP 500 from 127.0.0.1: model crashed"))
    assert not unreadable_reply(ProviderError("ollama error: model not found"))
    assert not unreadable_reply(RuntimeError(PARSE))  # not from a provider


def test_an_unreadable_reply_before_any_line_is_planned_once_more():
    result, provider, backend = run(ProviderError(PARSE), "click 100 200\n", max_turns=1)
    assert len(provider.calls) == 2
    assert _clicks(backend) == 1
    assert result.status != "error", result.error
    # The same turn again, with the reason; it does not use up a turn.
    assert turn_of(provider.calls[0]) == turn_of(provider.calls[1]) == "Turn 1 of 1"
    note = provider.calls[1]["messages"][1].content
    assert "could not be read by the model server" in note and "plain command lines" in note
    assert result.turns == 1


def test_a_second_unreadable_reply_for_the_same_turn_stops_with_a_clear_message():
    result, provider, backend = run(ProviderError(PARSE), ProviderError(PARSE), 'click 1 1\ndone "never"\n')
    assert len(provider.calls) == 2, "never a third call for one turn"
    assert _clicks(backend) == 0
    assert result.status == "error"
    assert "could not read the model's reply twice in a row" in result.error
    assert "XML syntax error" in result.error and "pick another model" in result.error


def test_never_again_once_a_line_of_the_turn_went_out():
    result, provider, backend = run(["click 100 200\n", ProviderError(PARSE)], 'click 100 200\ndone "twice"\n')
    assert len(provider.calls) == 1, "a line of the turn was handed on: planning again could repeat it"
    assert _clicks(backend) <= 1  # the stop may cancel it before it is posted; never twice
    assert result.status == "error" and "XML syntax error" in result.error
    assert "twice in a row" not in result.error


def test_another_provider_error_still_stops_at_once():
    result, provider, _ = run(ProviderError("HTTP 400 from 127.0.0.1: bad request"), 'done "never"\n')
    assert len(provider.calls) == 1
    assert result.status == "error" and "HTTP 400" in result.error


def test_once_per_turn_a_later_turn_may_be_planned_again_too():
    result, provider, backend = run(
        ProviderError(PARSE),
        "click 100 200\n",  # turn 1, after one retry
        ProviderError(PARSE),
        "click 300 400\n",  # turn 2, after its own retry
        max_turns=2,
    )
    assert [turn_of(c) for c in provider.calls] == ["Turn 1 of 2", "Turn 1 of 2", "Turn 2 of 2", "Turn 2 of 2"]
    assert _clicks(backend) == 2
    assert result.status != "error", result.error
    assert result.turns == 2
