"""Nemotron 3.5 Decision (`--decider nemotron`), ported from public #583.

The Freefall lead's conditions for the port:
- it answers in the same shape as the other deciders (Answer rows, and the
  gate's Verdict);
- bad, malformed or empty output fails closed: the gate asks, the speech
  check skips the utterance;
- no real provider call in tests (every request goes to a MockTransport);
- no key is sent, and no key, URL or reply body reaches a message or log.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import contextmanager
from unittest.mock import patch

import httpx
import pytest

from freefall.audio.voice import VoicePipeline
from freefall.commands import parse_line
from freefall.decide.base import Answer, MalformedDecision, Question
from freefall.decide.jev import JevDecider
from freefall.decide.nemotron import MODEL, NemotronDecider
from freefall.safety.gate import SafetyGate, Verdict
from brain_host import as_brain_host


@pytest.fixture(autouse=True)
def _mac_brain(monkeypatch):
    # The gates in this file name macOS: the brain reads key names like a Mac
    # on every runner (tests/conftest.py).
    as_brain_host(monkeypatch, "macos")


SECRET = "sk-" + "nemotron" * 4  # built at runtime: not a real key, and no scanner hit
QUESTIONS = [
    Question("done", "predicate", "Open?"),
    Question("target", "choice", "Which?", ["a", "b"]),
    Question("risk", "score", "Risk?", levels=3),
]
GOOD = {
    "answers": {
        "done": {"type": "noul", "noul": 0.9, "probabilities": {"yes": 0.9, "no": 0.1}},
        "target": {"type": "choice", "choice": "b", "probabilities": {"a": 0.2, "b": 0.8}},
        "risk": {"type": "score", "score": 0.4, "confidence": 0.7},
    }
}


@contextmanager
def server(reply, seen=None):
    """A Nemotron server that only exists in this process."""

    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return reply(request) if callable(reply) else reply

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    # Jev opens its own httpx.AsyncClient; Nemotron uses the pooled one.
    with (
        patch("httpx.AsyncClient", return_value=client),
        patch("freefall.decide.nemotron.client", return_value=client),
    ):
        yield


def ok(body) -> httpx.Response:
    return httpx.Response(200, json=body)


# ------------------------------------------------ same shape as the other deciders
def test_answers_have_the_same_shape_as_jev():
    with server(ok(GOOD)):
        nemo = asyncio.run(NemotronDecider().decide(QUESTIONS, text="hi"))
    with server(ok(GOOD)):
        jev = asyncio.run(JevDecider(api_key="test").decide(QUESTIONS, text="hi"))
    assert all(type(a) is Answer for a in nemo)

    def shape(rows):
        return [{k: v for k, v in vars(a).items() if k not in ("backend", "latency_ms")} for a in rows]

    assert shape(nemo) == shape(jev)
    assert {a.backend for a in nemo} == {f"nemotron:{MODEL}"}


def test_gate_verdict_has_the_same_shape_as_with_jev():
    reply = ok({"answers": {"risk": {"type": "score", "score": 4}}})

    def verdict(decider):
        with server(reply):
            return asyncio.run(
                SafetyGate(decider, platform="macos").check(
                    parse_line("click 500 300"), None, "Task: open the weather app"
                )
            )

    nemo, jev = verdict(NemotronDecider()), verdict(JevDecider(api_key="test"))
    assert type(nemo) is type(jev) is Verdict
    assert (
        (nemo.action, nemo.risk, nemo.reason)
        == (jev.action, jev.risk, jev.reason)
        == ("confirm", 1.0, "risk 1.00 >= 0.6")
    )
    assert nemo.backend == f"nemotron:{MODEL}"


# ------------------------------------------------ fail closed on bad output
MALFORMED = {
    "HTTP 500": httpx.Response(500, text="internal error"),
    "HTTP 400 JSON": httpx.Response(400, json={"error": "bad request"}),
    "empty body": httpx.Response(200, content=b""),
    "not JSON": httpx.Response(200, text="<html>gateway</html>"),
    "JSON list": ok([]),
    "JSON null": ok(None),
    "no answers": ok({}),
    "empty answers": ok({"answers": {}}),
    "answers as a list": ok({"answers": [{"name": "risk", "type": "score", "score": 0}]}),
    "row not an object": ok({"answers": {"risk": "low"}}),
    "no score": ok({"answers": {"risk": {"type": "score"}}}),
    "score out of range": ok({"answers": {"risk": {"type": "score", "score": 9}}}),
    "negative score": ok({"answers": {"risk": {"type": "score", "score": -1}}}),
    "score as text": ok({"answers": {"risk": {"type": "score", "score": "0"}}}),
    "score as boolean": ok({"answers": {"risk": {"type": "score", "score": False}}}),
    "NaN score": httpx.Response(200, content=b'{"answers": {"risk": {"type": "score", "score": NaN}}}'),
    "wrong type": ok({"answers": {"risk": {"type": "noul", "noul": 0.0}}}),
    "noul without a value": ok({"answers": {"risk": {"type": "noul"}}}),
    "another question": ok({"answers": {"other": {"type": "score", "score": 0}}}),
    "an extra answer": ok({"answers": {"risk": {"type": "score", "score": 0}, "other": {"type": "score", "score": 0}}}),
}


@pytest.mark.parametrize("reply", MALFORMED.values(), ids=MALFORMED.keys())
def test_bad_output_raises_malformed_decision(reply):
    with server(reply), pytest.raises(MalformedDecision):
        asyncio.run(NemotronDecider().decide([QUESTIONS[2]], text="hi"))


@pytest.mark.parametrize("reply", MALFORMED.values(), ids=MALFORMED.keys())
def test_gate_asks_on_bad_output(reply):
    # A neutral click the offline check alone would allow: a malformed reply
    # must not fall back to it, and must never read as "no risk".
    cmd, task = parse_line("click 500 300"), "Task: open the weather app"
    assert asyncio.run(SafetyGate(platform="macos").check(cmd, None, task)).action == "allow"
    with server(reply):
        v = asyncio.run(SafetyGate(NemotronDecider(), platform="macos").check(cmd, None, task))
    assert v.action == "confirm" and v.risk is None
    assert v.backend.startswith(f"nemotron:{MODEL} (malformed reply)")


@pytest.mark.parametrize("reply", list(MALFORMED.values())[:8], ids=list(MALFORMED)[:8])
def test_speech_check_skips_the_utterance_on_bad_output(reply):
    loop = VoicePipeline(stt=None, decider=NemotronDecider())
    with server(reply):
        probability, _ = asyncio.run(loop._addressed("open safari"))
    assert probability is None


def test_an_unreachable_server_is_a_failed_decider_like_any_other():
    # Unchanged rule: a decider that fails or times out gets the offline
    # check (which asks for risky lines); only a reply it sent fails closed.
    def refuse(request):
        raise httpx.ConnectError("connection refused", request=request)

    with server(refuse):
        v = asyncio.run(
            SafetyGate(NemotronDecider(), platform="macos").check(
                parse_line("click 500 300"), None, "Task: send the payment"
            )
        )
    assert v.action == "confirm" and v.backend == "local (decider failed: ConnectError)"


# ------------------------------------------------ no key, nothing leaked
def test_no_key_is_sent_and_nothing_leaks(monkeypatch, caplog, capsys):
    for env in ("FREEFALL_NEMOTRON_API_KEY", "TYPESAFE_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.setenv(env, SECRET)
    seen: list[httpx.Request] = []
    caplog.set_level(logging.DEBUG)
    echo = httpx.Response(500, json={"error": {"message": f"bad key {SECRET}"}})
    with server(echo, seen), pytest.raises(MalformedDecision) as err:
        asyncio.run(NemotronDecider(base_url="http://127.0.0.1:18004/v1").decide([QUESTIONS[2]], text="hi"))
    with server(echo):
        v = asyncio.run(
            SafetyGate(NemotronDecider(), platform="macos").check(parse_line("click 500 300"), None, "Task: x")
        )
    request = seen[0]
    assert "authorization" not in request.headers and "x-api-key" not in request.headers
    assert SECRET not in request.content.decode()
    for text in (str(err.value), v.reason, v.backend, caplog.text, *capsys.readouterr()):
        assert SECRET not in text and "bad key" not in text
    # httpx's own request log names the (credential-free, checked) URL; our
    # messages do not.
    for text in (str(err.value), v.reason, v.backend):
        assert "18004" not in text and "127.0.0.1" not in text
    assert json.loads(request.content)["state"] == {"text": "hi", "context": {}}
