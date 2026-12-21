"""public #1225: a model on this computer gets time to read a screenshot, and
a timeout says what helps.

On a modest GPU a local vision model can need over a minute before its first
token for a 1920 px screenshot; the provider read timeout was 60 s for every
server. A loopback server now gets LOCAL_TIMEOUT (the task's own time limit
still ends a long run), and a timeout with a local model tells a Linux client
to send smaller screenshots with --max-width.

No network: the HTTP clients are only built, the planner is a fake.
"""

import asyncio

import httpx
import pytest
from brain_host import as_brain_host
from test_background_recovery import planner
from test_server import client, send, until

from freefall.config import Config
from freefall.providers import _http
from freefall.providers._http import DEFAULT_TIMEOUT, LOCAL_TIMEOUT, timeout_for
from freefall.providers.fake import FakeProvider
from freefall.server.session import slow_local_hint, timed_out, with_hint


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1:11434/v1", "http://localhost:1234/v1/chat", "http://[::1]:8000/v1", "http://127.0.0.2:9"]
)
def test_a_loopback_server_gets_the_local_timeout(url):
    assert timeout_for(url) == LOCAL_TIMEOUT
    assert LOCAL_TIMEOUT.read > DEFAULT_TIMEOUT.read >= 60


@pytest.mark.parametrize("url", ["https://openrouter.ai/api/v1", "http://gpu-box.lan:11434/v1", "", "not a url"])
def test_anything_else_keeps_the_default(url):
    assert timeout_for(url) == DEFAULT_TIMEOUT


def test_the_pooled_client_uses_it():
    async def run():
        try:
            local = _http.client("http://127.0.0.1:11434")
            remote = _http.client("https://openrouter.ai")
            return local.timeout.read, remote.timeout.read
        finally:
            await _http.aclose_all()

    assert asyncio.run(run()) == (LOCAL_TIMEOUT.read, DEFAULT_TIMEOUT.read)


def test_the_hint_names_the_flag_for_a_local_model_on_linux():
    local = Config(provider="ollama:qwen2.5vl:3b")
    assert "--max-width 1280" in slow_local_hint(local, "linux")
    assert "--max-width" not in slow_local_hint(local, "windows")
    assert slow_local_hint(local, "macos")
    assert slow_local_hint(Config(provider="openrouter:google/gemini-3.1-flash-lite"), "linux") == ""
    assert slow_local_hint(Config(provider="not a spec"), "linux") == ""


def test_the_hint_is_never_cut():
    hint = slow_local_hint(Config(provider="ollama:m"), "linux")
    message = with_hint("Task failed: " + "x" * 400, hint)
    assert len(message) == 300 and message.endswith(hint)
    assert with_hint("short", "") == "short"
    assert timed_out("ReadTimeout") and timed_out("Task exceeded its time limit")
    assert not timed_out("HTTP 500 from host")


def test_a_local_model_read_timeout_tells_the_linux_client_what_helps(monkeypatch):
    as_brain_host(monkeypatch, "linux")

    class Slow(FakeProvider):
        async def stream(self, *a, **kw):
            raise httpx.ReadTimeout("timed out")
            yield ""  # an async generator

    planner(monkeypatch, [["done"]], [])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: Slow())

    async def run():
        async with client("dry-run", platform="linux") as (ws, s):
            s.cfg.provider = "ollama:qwen2.5vl:3b"
            await send(ws, "input.text.append", text="What app is open on my screen?")
            return await until(ws, "error")

    error = asyncio.run(run())
    assert "Timeout" in error["message"] or "time" in error["message"]
    assert "--max-width 1280" in error["message"]
