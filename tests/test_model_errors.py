"""A failed model call reaches the user with its real cause (#96): the
brain names the model, the adapter keeps the server's reason, and nothing
on the way shows a key or a full URL. Every key here is synthetic."""

import asyncio
import json

import httpx
import pytest

from freefall.brain import RunResult
from freefall.config import Config
from freefall.providers import _http, get_provider
from freefall.providers.base import Message, ProviderError
from freefall.redact import error_text
from freefall.server.session import failure_message
from freefall.types import Frame

import test_brain

AT = "@"  # URL credentials built at runtime, so no literal looks like an address
FAKE_KEY = "-".join(["sk", "test", "synthetic0123456789abcdef"])  # built at runtime


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", FAKE_KEY)


@pytest.fixture
def responses(monkeypatch):
    """OpenAI Responses calls answered by `handler` (a MockTransport)."""
    real = httpx.AsyncClient

    def install(handler):
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
        return get_provider("openai:gpt-test", Config())

    return install


def fail_with(provider):
    async def go():
        return [c async for c in provider.stream([Message("user", "hi")], images=(Frame(b"j", 4, 2, 0.0),))]

    with pytest.raises(ProviderError) as e:
        asyncio.run(go())
    return str(e.value)


@pytest.mark.parametrize(
    "status, body, shown",
    [
        (
            401,
            {"error": {"message": "Incorrect API key provided: KEY", "code": "invalid_api_key"}},
            "HTTP 401 from api.openai.com: Incorrect API key provided: [redacted] (invalid_api_key)",
        ),
        (
            429,
            {"error": {"message": "Rate limit reached for requests", "code": "rate_limit_exceeded"}},
            "HTTP 429 from api.openai.com: Rate limit reached for requests (rate_limit_exceeded)",
        ),
        (
            404,
            {"error": {"message": "The model `gpt-test` does not exist", "code": "model_not_found"}},
            "HTTP 404 from api.openai.com: The model `gpt-test` does not exist (model_not_found)",
        ),
    ],
)
def test_responses_http_error_keeps_the_reason(key, responses, status, body, shown):
    body = json.loads(json.dumps(body).replace("KEY", FAKE_KEY))
    msg = fail_with(responses(lambda r: httpx.Response(status, json=body)))
    assert msg == shown and FAKE_KEY not in msg


def test_responses_reply_that_is_not_a_stream_says_so(key, responses):
    provider = responses(
        lambda r: httpx.Response(200, content=b"<html>login</html>", headers={"content-type": "text/html"})
    )
    assert fail_with(provider) == "api.openai.com sent no stream events (reply type text/html)"


@pytest.mark.parametrize(
    "mime, body",
    [
        ("text/html", "<html>login</html>"),
        ("application/json", json.dumps({"choices": [{"message": {"content": 'done "Q3 Report"'}}]})),
    ],
)
def test_non_stream_reply_stops_the_brain_without_resending_the_screen(monkeypatch, mime, body):
    requests = []

    def reply(request):
        requests.append(request)
        return httpx.Response(200, text=body, headers={"content-type": f"{mime}; charset=utf-8"})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            monkeypatch.setattr(_http, "client", lambda base_url: client)
            brain, *_ = test_brain.make("", max_turns=6)
            brain.provider = get_provider("lmstudio:test")
            return await brain.run("Read the report title")

    result = asyncio.run(run())
    assert len(requests) == 1 and b"data:image/" in requests[0].content
    assert result.status == "error" and result.commands == 0
    assert failure_message(result) == (
        f"Model call failed (lmstudio:test): localhost sent no stream events (reply type {mime})"
    )


def test_responses_malformed_event_says_so(key, responses):
    provider = responses(lambda r: httpx.Response(200, content=b"data: {not json\n\n"))
    assert fail_with(provider) == "api.openai.com sent a reply that is not valid JSON"


def test_responses_failed_event_keeps_the_reason(key, responses):
    event = {"type": "response.failed", "response": {"error": {"code": "server_error", "message": "overloaded"}}}
    provider = responses(lambda r: httpx.Response(200, content=f"data: {json.dumps(event)}\n\n".encode()))
    assert fail_with(provider) == "OpenAI Responses: response.failed: overloaded (server_error)"


def test_error_text_names_the_host_and_hides_urls():
    request = httpx.Request("POST", "https://user:pw" + AT + "api.example.com/v1/models/x?key=AIza" + "S" * 35)
    assert error_text(httpx.ConnectError("All connection attempts failed", request=request)) == (
        "ConnectError: All connection attempts failed (api.example.com)"
    )
    assert error_text(httpx.ReadTimeout("", request=request)) == "ReadTimeout (api.example.com)"
    text = error_text(RuntimeError("failed for url 'https://user:pw" + AT + "api.example.com/v1/x?key=abc'\nmore"))
    assert text == "RuntimeError: failed for url 'https://api.example.com/…' more"
    assert error_text(ProviderError("HTTP 500 from api.example.com")) == "HTTP 500 from api.example.com"


def test_error_text_scrubs_before_cutting(monkeypatch):
    # From public #276 (5aranx): a key at the cut-off is never half visible.
    monkeypatch.setenv("OPENAI_API_KEY", FAKE_KEY)
    text = error_text(RuntimeError("401 " + "x" * 280 + FAKE_KEY))
    assert "synthetic" not in text and FAKE_KEY[:8] not in text and len(text) <= 300


def run_failing(monkeypatch, provider_fails):
    """A real brain run whose model stream (or dispatch) raises."""
    monkeypatch.setenv("OPENAI_API_KEY", FAKE_KEY)
    brain, provider, *_ = test_brain.make("click 10 10\n")

    if provider_fails:

        async def fail(*args, **kwargs):
            raise httpx.ConnectError(
                f"refused, key {FAKE_KEY}", request=httpx.Request("POST", "https://llm.example/v1")
            )
            yield  # an async generator, like a real adapter

        provider.stream = fail
    else:

        async def broken(*args, **kwargs):
            raise RuntimeError("executor went away")

        brain._dispatch = broken

    async def no_wait(s):
        pass

    brain._blip_sleep = no_wait
    return asyncio.run(brain.run("search for Jev"))


def test_brain_names_the_model_when_its_call_fails(monkeypatch):
    result = run_failing(monkeypatch, provider_fails=True)
    assert result.status == "error" and result.failed_model == "fake:scripted"
    # A connection error is a blip: planned once more (a model failure says what to do next), then
    # the error leads with the next step.
    detail = "ConnectError: refused, key [redacted] (llm.example)"
    assert (
        result.error
        == f"Check your connection or proxy, then try again. (the model call failed after one retry: {detail})"
    )
    message = failure_message(result)
    assert message == f"Model call failed (fake:scripted): {result.error}"
    assert "verification" not in message


def test_a_failure_outside_the_model_is_not_blamed_on_it(monkeypatch):
    result = run_failing(monkeypatch, provider_fails=False)
    assert result.status == "error" and result.failed_model == ""
    assert failure_message(result) == "Task failed: RuntimeError: executor went away"


def test_without_verification_only_for_a_done_claim():
    for status in ("error", "max_turns", "timeout", "stuck", "stopped"):
        assert "verification" not in failure_message(RunResult(status, error="x", turns=2))
    claim = RunResult("unverified", summary="sent", error="model said done but step_done returned no verdict")
    assert (
        failure_message(claim) == "Task ended without verification: model said done but step_done returned no verdict"
    )
