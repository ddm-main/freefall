"""Gemini Decision models on Google's Decisions API (`--decider gemini-decision`).

Request and reply shapes follow https://aistudio.google.com/docs/decisions-api
(POST /v1beta/decisions). No real provider call in
these tests: every request goes to a MockTransport. A malformed reply fails
closed (MalformedDecision: the safety gate asks); a busy or unreachable
backend is a failed decider. No key, URL or reply body reaches a message.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager
from unittest.mock import patch

import httpx
import pytest

from freefall.config import Config
from freefall.decide import get_decider
from freefall.decide.base import MalformedDecision, Question, risk
from freefall.decide.gemini_decisions import MODEL, GeminiDecider, option_ids
from freefall.safety import egress
from freefall.types import Frame

SECRET = "AIza" + "gemini" * 5  # built at runtime: not a real key
QUESTIONS = [
    Question("done", "predicate", "Open?"),
    Question("target", "choice", "Which?", ["Send", " padded "]),
    Question("risk", "score", "Risk?", levels=3),
]
GOOD = {
    "answers": {
        "done": {"type": "noul", "noul": 0.9, "confidence": 0.9},
        "target": {
            "type": "choice",
            "choice": "Send",
            "probabilities": {"Send": 0.8, "option 2": 0.2},
            "confidence": 0.8,
        },
        "risk": {"type": "score", "score": 1.4, "probabilities": {"0": 0.1, "1": 0.4, "2": 0.5}, "confidence": 0.6},
    },
    "usage": {"total_input_tokens": 321, "total_output_tokens": 0},
}


@contextmanager
def server(reply, seen=None):
    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return reply(request) if callable(reply) else reply

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    with patch("freefall.decide.gemini_decisions.client", return_value=client):
        yield


def decide(reply, questions=QUESTIONS, seen=None, **kw):
    d = GeminiDecider(api_key=SECRET, base_url="https://generativelanguage.googleapis.com/v1beta")
    with server(reply, seen):
        return d, asyncio.run(d.decide(questions, **kw))


def test_request_matches_the_documented_shape():
    seen: list[httpx.Request] = []
    frame = Frame(jpeg=b"\xff\xd8jpeg", width=10, height=10, t=0)
    decide(
        httpx.Response(200, json=GOOD),
        seen=seen,
        text="Proposed action: press return",
        images=[frame],
        state={"app": "Mail"},
    )
    (req,) = seen
    assert req.method == "POST"
    assert str(req.url) == "https://generativelanguage.googleapis.com/v1beta/decisions"
    assert req.headers["x-goog-api-key"] == SECRET
    assert SECRET not in str(req.url)
    body = json.loads(req.content)
    assert body["model"] == MODEL == "gemini-decision-2"
    text, state, image = body["input"]
    assert text == {"type": "text", "text": "Proposed action: press return\n"}
    assert state["type"] == "text" and '"app": "Mail"' in state["text"] and state["text"].endswith("\n")
    assert image == {"type": "image", "data": frame.b64(), "mime_type": "image/jpeg"}
    q = body["questions"]
    assert q["done"] == {"type": "noul", "instructions": "Open?"}
    # Option ids may not have leading or trailing whitespace: that one gets an id and keeps its text.
    assert q["target"] == {"type": "choice", "instructions": "Which?", "criteria": {"Send": "", "option 2": " padded "}}
    assert q["risk"]["type"] == "score" and len(q["risk"]["criteria"]) == 3


def test_answers_map_back_to_the_shared_shape():
    d, (done, target, score) = decide(httpx.Response(200, json=GOOD))
    assert done.kind == "predicate" and done.probability == 0.9 and done.confidence == 0.9
    assert target.choice == "Send" and target.probabilities == {"Send": 0.8, " padded ": 0.2}
    assert score.score == 1.4 and score.probabilities == {"0": 0.1, "1": 0.4, "2": 0.5}
    assert {a.backend for a in (done, target, score)} == {"gemini-decision:gemini-decision-2"}
    assert d.input_tokens == 321


def test_mapped_option_id_comes_back_as_its_option():
    reply = json.loads(json.dumps(GOOD))
    reply["answers"]["target"]["choice"] = "option 2"
    _, (_, target, _) = decide(httpx.Response(200, json=reply))
    assert target.choice == " padded "


def test_noul_may_reach_0_and_1():
    # Decision 2 covers [0, 1]; the docs warn against asserting [0.01, 0.99].
    for p in (0.0, 1.0):
        reply = {"answers": {"done": {"type": "noul", "noul": p, "confidence": 1.0}}}
        _, (a,) = decide(httpx.Response(200, json=reply), questions=QUESTIONS[:1])
        assert a.probability == p


@pytest.mark.parametrize(
    "reply",
    [
        {"answers": {}, "prompt_feedback": {"block_reason": "safety"}},
        {"answers": {"done": {"type": "noul", "noul": 1.2}}},
        {"answers": {"done": {"type": "choice", "choice": "x"}}},
        {"answers": {"done": {"type": "noul"}}},
        {"answers": {"other": {"type": "noul", "noul": 0.2}}},
        {"answers": []},
        {"nothing": True},
        "not json",
    ],
)
def test_malformed_reply_fails_closed(reply):
    response = httpx.Response(200, text=reply) if isinstance(reply, str) else httpx.Response(200, json=reply)
    with pytest.raises(MalformedDecision) as err:
        decide(response, questions=QUESTIONS[:1])
    assert SECRET not in str(err.value) and "googleapis" not in str(err.value)


def test_unknown_choice_fails_closed():
    reply = json.loads(json.dumps(GOOD))
    reply["answers"]["target"]["choice"] = "Delete"
    with pytest.raises(MalformedDecision):
        decide(httpx.Response(200, json=reply))


def test_bad_request_fails_closed_without_echoing_the_body():
    body = {"error": {"message": f"key {SECRET} invalid"}}
    with pytest.raises(MalformedDecision) as err:
        decide(httpx.Response(400, json=body), questions=QUESTIONS[:1])
    assert str(err.value) == "Gemini Decisions answered HTTP 400"


@pytest.mark.parametrize("status", [429, 500, 503])
def test_busy_backend_is_a_failed_decider_not_an_answer(status):
    with pytest.raises(RuntimeError) as err:
        decide(httpx.Response(status, json={"error": {"message": SECRET}}), questions=QUESTIONS[:1])
    assert not isinstance(err.value, MalformedDecision)
    assert SECRET not in str(err.value)


def test_question_names_must_fit_the_api():
    with pytest.raises(ValueError):
        decide(httpx.Response(200, json=GOOD), questions=[Question("has space", "predicate", "x")])


def test_no_key_no_request(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    seen: list = []
    d = GeminiDecider(api_key=None)
    with server(httpx.Response(200, json=GOOD), seen), pytest.raises(RuntimeError):
        asyncio.run(d.decide(QUESTIONS[:1]))
    assert seen == []


def test_registry_and_models():
    cfg = Config()
    assert get_decider("gemini-decision", cfg).model == "gemini-decision-2"
    assert get_decider("gemini-decision:gemini-decision-1", cfg).model == "gemini-decision-1"
    with pytest.raises(ValueError):
        get_decider("gemini-decision:gemini-4-neon", cfg)
    # Spelled like openai:gpt-6-luna (public #1564).
    assert get_decider("gemini:gemini-decision-2", cfg).model == "gemini-decision-2"
    with pytest.raises(ValueError):
        get_decider("gemini:gemini-3.1-flash-lite", cfg)


def test_doctor_and_egress_see_the_gemini_key():
    from freefall.cli import _key_vendor

    assert _key_vendor("gemini:gemini-decision-2") == "gemini"
    assert _key_vendor("gemini-decision") == "gemini"
    assert not egress.is_local("decider", "gemini:gemini-decision-2", Config())


def test_it_is_not_local():
    # Frames and text go to Google: egress treats it like any hosted decider.
    assert not egress.is_local("decider", "gemini-decision", Config())


def test_the_gate_reads_its_risk_score():
    # The standard risk question goes through unchanged: a score on 0..levels-1.
    q = risk(5)
    reply = {"answers": {"risk": {"type": "score", "score": 3.6, "confidence": 0.7}}}
    _, (a,) = decide(httpx.Response(200, json=reply), questions=[q])
    assert a.score == 3.6


def test_option_ids_are_unique():
    ids = option_ids(["option 2", " x ", "ok"])
    assert list(ids.values()) == ["option 2", " x ", "ok"]
    assert len(set(ids)) == 3
