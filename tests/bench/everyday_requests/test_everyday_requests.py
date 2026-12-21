"""Everyday spoken requests, first try, with a stub model (docs/bench-everyday.md).

Each request is spoken the way the app sends an on-device transcript
(`input.text.append`, spoken), to a real brain session over a real
WebSocket, in Background mode (the app's default). The client is a
simulated Mac (everyday_mac.FakeMac); the planner is a fixed stub, and every
network call fails the test. A case passes when its check finds the Mac in
the right state after the first try.

RECORDED is the result we last measured. A case that starts passing or
failing fails this test until RECORDED and docs/bench-everyday.md say so.
"""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from everyday_cases import CASES, STILL_PAGE, Case, Outcome
from everyday_mac import FakeMac
from brain_host import as_brain_host
from freefall.config import Config
from freefall.server import Hub
from freefall.server.session import HEADER
from ws_test_server import APP_OWNER_TOKEN, owner_fields, socket_dir, ws_connection

# True: correct on the first try. Measured with this stub model and FakeMac.
RECORDED = {
    "press-7": True,
    "scroll-down": True,
    "open-calculator-and-add": True,
    "open-safari-and-mail": True,
    "switch-to-safari": True,
    "reload-in-text-editor": True,
    "next-tab": True,
    "zoom-in": True,
    "type-hello-world": True,
    "open-downloads": True,
    # Was reported done while the page stayed still (the benchmark's failure);
    # an instant scroll now waits for the screen and says nothing moved.
    "scroll-down-still-page": True,
}
MEASURED: dict[str, bool] = {}


class StubModel:
    """Writes the case's lines, one string per turn; past the end, done."""

    name = "fake:everyday"
    timing = None

    def __init__(self, turns):
        self.turns = list(turns)
        self.calls = 0

    async def stream(self, *args, **kwargs):
        i = self.calls
        self.calls += 1
        yield self.turns[i] if i < len(self.turns) else 'done "nothing more to do"\n'


async def _send(ws, kind, **data):
    await ws.send(json.dumps(dict(type=kind, data=data)))


async def run_case(case: Case, monkeypatch, timeout: float = 20.0) -> tuple[FakeMac, Outcome]:
    as_brain_host(monkeypatch, "macos")
    model = StubModel(case.model)
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *a, **k: model)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")  # never used: the stub plans
    mac = FakeMac(front=case.front, running=set(case.running), page_scrolls=case.page_scrolls)
    config = Config(provider="openai:gpt-6-luna", decider="local", stt="fake:search", app_response_timeout_s=0.4)
    hub = Hub(config, owner_token=APP_OWNER_TOKEN)
    t0 = time.monotonic()
    seq = 0
    errors: list[str] = []
    seen: list[str] = []  # event types, for a failure message
    asked: list[str] = []  # confirmations the user was asked
    state = "none"

    def now() -> float:
        return time.monotonic() - t0

    async def show(ws) -> None:
        """A new frame of the Mac as it is now (the same picture if nothing changed)."""
        nonlocal seq
        seq += 1
        at = now()
        await ws.send(HEADER.pack(1, at, seq) + mac.jpeg())
        await _send(ws, "media.frame.meta", seq=seq, display=7, captured=at)
        await _send(ws, "client.state", held=[], frontmost_app=mac.front)

    with socket_dir() as tmp:
        async with ws_connection(hub.websocket, tmp + "/ws") as ws:
            await _send(
                ws,
                "session.create",
                mode="background",
                modes=["dry-run", "background", "drive"],
                **owner_fields(),
                displays=[dict(id=7, width_pt=64, height_pt=48, scale=2, origin=[0, 0])],
            )
            async with asyncio.timeout(3):
                while not hub.sessions:
                    await asyncio.sleep(0.01)
            await show(ws)
            s = next(iter(hub.sessions))
            await s.ring.wait_first()

            async def loop() -> None:
                """Act as the Mac until the task ends: answer every command, then show the screen."""
                nonlocal state
                while s.job is None:
                    await asyncio.sleep(0.01)
                while True:
                    try:
                        raw = await asyncio.wait_for(ws.recv(), 0.05)
                    except TimeoutError:
                        if s.job.done():
                            return
                        continue
                    if isinstance(raw, bytes):
                        continue
                    event = json.loads(raw)
                    data = event["data"]
                    seen.append(event["type"])
                    if event["type"] == "error":
                        errors.append(data.get("message", ""))
                    elif event["type"] == "confirm.request":
                        # The user says yes; the count goes in the outcome.
                        asked.append(data.get("summary") or data.get("line") or "?")
                        await _send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=True)
                    elif event["type"] == "task.updated" and data.get("title") == case.text:
                        state = data.get("state", state)
                    elif event["type"] == "computer.commands":
                        for c in data["cmds"]:
                            ok, error, observed = mac.run(c["line"])
                            result = dict(cmd_id=c["cmd_id"], at=now(), ok=ok, observed=observed)
                            if error:
                                result["error"] = error
                            await _send(ws, "computer.command.results", results=[result])
                            await asyncio.sleep(0.01)
                            await show(ws)

            await _send(ws, "input.text.append", text=case.text, spoken=True)
            try:
                await asyncio.wait_for(loop(), timeout)
            except TimeoutError:
                raise AssertionError(f"{case.id} did not finish in {timeout} s; events {seen[-30:]}") from None
            await asyncio.wait_for(s.job, 1)
    return mac, Outcome(state=state, errors=tuple(errors), model_turns=model.calls, confirmations=tuple(asked))


ALL = CASES + (STILL_PAGE,)


@pytest.mark.parametrize("case", ALL, ids=[c.id for c in ALL])
def test_everyday_request_first_try(case, monkeypatch):
    mac, outcome = asyncio.run(run_case(case, monkeypatch))
    why = case.check(mac, outcome)
    print(f"\n{case.id}: {'correct' if why is None else 'wrong: ' + why} | lines {mac.lines} | {outcome}")
    MEASURED[case.id] = why is None
    assert (why is None) == RECORDED[case.id], (
        f"{case.id} is now {'correct' if why is None else 'wrong'} ({why}); update RECORDED and docs/bench-everyday.md"
    )


def test_ten_requests_and_their_sources():
    assert len(CASES) == 10 and len({c.id for c in CASES}) == 10
    assert sum(c.source == "benchmark" for c in CASES) == 5
    assert sum(c.source == "ours" for c in CASES) == 4
    assert set(RECORDED) == {c.id for c in ALL}


def test_first_try_score():
    """The score line CI prints: the ten requests, then the still page."""
    if set(MEASURED) != set(RECORDED):
        pytest.skip("score needs every case in this run (run the whole folder)")
    ten = sum(MEASURED[c.id] for c in CASES)
    print(f"\neveryday requests, first try with a stub model: {ten}/10; still page: {MEASURED[STILL_PAGE.id]}")
    assert ten == sum(RECORDED[c.id] for c in CASES)
