"""One retry for a model blip, only before any line of the turn ran.

A single 429, 5xx, timeout or dropped stream used to end the task with "That
did not work". The brain now plans the same turn once more after a short wait
(1 s, or the server's Retry-After up to 5 s) when nothing of the turn went to
the dispatcher, and a failure that ends the task says what to do next.
Offline: a fake provider, a recording input backend, no model or real input.
"""

import asyncio

import httpx
import pytest

from freefall.decide.fake import FakeDecider
from freefall.providers import _http
from freefall.providers.base import ProviderError, blip_delay, next_step, parse_retry_after
from test_brain import _clicks, _live
from test_unreadable_reply_retry import Planner, turn_of

REQ = httpx.Request("POST", "https://api.example.com/v1/chat")


def run(*replies, max_turns=4, stop_during_wait=False):
    brain, _, backend, _ = _live(
        "", decider=FakeDecider({"risk": 0, "step_done": 0.99}), max_turns=max_turns, early_done_threshold=None
    )
    brain.provider = Planner(*replies)
    waits: list[float] = []

    async def no_wait(s):
        waits.append(s)
        if stop_during_wait:
            brain.killswitch.trigger("user")

    brain._blip_sleep = no_wait
    result = asyncio.run(brain.run("open the report"))
    return result, brain.provider, backend, waits


@pytest.mark.parametrize(
    "exc",
    [
        ProviderError("HTTP 503 from api.example.com: overloaded", status=503),
        ProviderError("HTTP 429 from api.example.com: rate limited", status=429),
        ProviderError("HTTP 502 from api.example.com: bad gateway"),  # an adapter that sets no status
        httpx.ReadTimeout("timed out", request=REQ),
        httpx.ConnectError("refused", request=REQ),
        httpx.RemoteProtocolError("peer closed connection without sending complete message body", request=REQ),
    ],
)
def test_a_blip_before_any_line_is_planned_once_more(exc):
    result, provider, backend, waits = run(exc, "click 100 200\n", max_turns=1)
    assert len(provider.calls) == 2
    assert _clicks(backend) == 1
    assert result.status != "error", result.error
    assert turn_of(provider.calls[0]) == turn_of(provider.calls[1]) == "Turn 1 of 1"
    assert waits == [1.0]


def test_retry_after_is_honoured_up_to_five_seconds():
    assert blip_delay(ProviderError("HTTP 429 from x", status=429, retry_after=3)) == 3
    assert blip_delay(ProviderError("HTTP 429 from x", status=429, retry_after=120)) == 5
    _, _, _, waits = run(ProviderError("HTTP 503 from x", status=503, retry_after=2.5), "click 1 1\n", max_turns=1)
    assert waits == [2.5]
    assert parse_retry_after("7") == 7 and parse_retry_after(" 1.5 ") == 1.5
    assert parse_retry_after("Wed, 21 Oct 2026 07:28:00 GMT") is None and parse_retry_after("-1") is None
    assert parse_retry_after(None) is None


def test_two_blips_in_a_row_stop_with_a_next_step():
    result, provider, backend, waits = run(
        ProviderError("HTTP 429 from api.example.com: rate limited", status=429),
        ProviderError("HTTP 429 from api.example.com: rate limited", status=429),
        'click 1 1\ndone "never"\n',
    )
    assert len(provider.calls) == 2, "one retry, never a second"
    assert _clicks(backend) == 0
    assert result.status == "error"
    assert result.error.startswith("Wait a minute or pick another model.")
    assert "after one retry" in result.error and "HTTP 429" in result.error


@pytest.mark.parametrize(
    "exc",
    [
        ProviderError("HTTP 401 from api.example.com: invalid key", status=401),
        ProviderError("HTTP 400 from api.example.com: bad request", status=400),
        ProviderError("HTTP 404 from api.example.com: model not found", status=404),
        ProviderError("the planner returned no text"),
    ],
)
def test_other_failures_are_not_retried(exc):
    result, provider, _, waits = run(exc, 'done "never"\n')
    assert len(provider.calls) == 1 and waits == []
    assert result.status == "error"


def test_a_refused_key_says_where_to_fix_it():
    result, *_ = run(ProviderError("HTTP 401 from api.example.com: invalid key", status=401))
    assert result.error.startswith("Re-enter the key in Settings > Models")
    assert "after one retry" not in result.error


def test_never_again_once_a_line_of_the_turn_went_out():
    result, provider, backend, waits = run(
        ["click 100 200\n", ProviderError("HTTP 503 from x", status=503)], 'click 100 200\ndone "twice"\n'
    )
    assert len(provider.calls) == 1, "a line of the turn was handed on: planning again could repeat it"
    # Handed to the dispatcher, but the failed stream cancels it before the
    # click is posted (the fake fails on the very next chunk). It still counts
    # as gone: no second plan of this turn.
    assert _clicks(backend) == 0
    assert waits == []
    assert result.status == "error" and result.error.startswith("Try again in a minute")


def test_a_stop_during_the_wait_ends_the_task_without_planning_again():
    result, provider, backend, waits = run(
        ProviderError("HTTP 503 from x", status=503), "click 1 1\n", stop_during_wait=True
    )
    assert waits == [1.0]
    assert len(provider.calls) == 1
    assert _clicks(backend) == 0
    assert result.status == "stopped"


def test_once_per_turn_a_later_turn_may_retry_too():
    blip = ProviderError("HTTP 503 from x", status=503)
    result, provider, backend, waits = run(blip, "click 100 200\n", blip, "click 300 400\n", max_turns=2)
    assert [turn_of(c) for c in provider.calls] == ["Turn 1 of 2", "Turn 1 of 2", "Turn 2 of 2", "Turn 2 of 2"]
    assert _clicks(backend) == 2 and waits == [1.0, 1.0]
    assert result.status != "error", result.error


def test_next_steps_by_cause():
    assert next_step(ProviderError("x", status=403)).startswith("Re-enter the key")
    assert next_step(ProviderError("x", status=429)) == "Wait a minute or pick another model."
    assert next_step(ProviderError("HTTP 500 from x: boom")) == "Try again in a minute or pick another model."
    assert next_step(httpx.ConnectTimeout("slow", request=REQ)) == "Check your connection or proxy, then try again."
    wrapped = ProviderError("stream failed")
    wrapped.__cause__ = httpx.ReadError("reset", request=REQ)
    assert next_step(wrapped).startswith("Check your connection") and blip_delay(wrapped) == 1.0
    assert next_step(ProviderError("HTTP 400 from x", status=400)) is None
    assert next_step(ValueError("x")) is None


def test_http_errors_carry_the_status_and_retry_after():
    def handler(request):
        return httpx.Response(503, headers={"retry-after": "2"}, json={"error": {"message": "overloaded"}})

    async def go():
        _http._clients.clear()
        loop = asyncio.get_running_loop()
        c = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        _http._clients["https://api.example.com"] = (loop, c)
        try:
            with pytest.raises(ProviderError) as streamed:
                async for _ in _http.sse_json("https://api.example.com/v1/chat", headers={}, payload={}):
                    pass
            with pytest.raises(ProviderError) as posted:
                await _http.post_json("https://api.example.com/v1/chat", headers={}, payload={})
        finally:
            await c.aclose()
            _http._clients.clear()
        return streamed.value, posted.value

    streamed, posted = asyncio.run(go())
    for e in (streamed, posted):
        assert e.status == 503 and e.retry_after == 2
        assert "HTTP 503" in str(e) and "overloaded" in str(e)


def test_the_turn_planned_again_still_gets_the_feedback_of_the_turn_before():
    """The failed call took the previous turn's feedback with it; the retry gets it back."""
    result, provider, _, waits = run(
        "frobnicate 1 2\n", ProviderError("HTTP 503 from x", status=503), 'done "ok"\n', max_turns=3
    )
    assert len(provider.calls) == 3 and waits == [1.0]
    failed, retried = (c["messages"][1].content for c in provider.calls[1:])
    said = "Your last reply had no valid command lines"
    assert said in failed, "turn 2 is told what went wrong in turn 1"
    assert said in retried, "and so is the same turn planned again"
    assert turn_of(provider.calls[1]) == turn_of(provider.calls[2])
