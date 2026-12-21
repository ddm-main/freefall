"""Review findings 5 and 6 on #73: the mouse button is let go where
it went down, not over whatever a drag ended on.

5. MCP act, Live act and Insert (`raw`) never let go of a held button, and
   the caller then went back to Listening.
6. After a 3 s stall on the move back, the server sent the move but not the
   release. The clients' own stops (Esc twice, takeover, closing) are tested
   in Swift (ClientTests) and Rust (session_fake.rs).

The fake planner and a fake decider scoring every action low; no real model.
"""

import asyncio
import json

from freefall.providers.fake import FakeProvider

from test_elements import client, payload
from test_gate_round3 import DELETE, LOW, REPORT
from test_server import send

DRAG = ["move 10 72", "hold mouse", "move 70 74"]  # from Report 01 onto Delete selected


def fast_let_go(monkeypatch):
    monkeypatch.setattr("freefall.brain.loop.LET_GO_TIMEOUT_S", 0.3)


async def _recv(ws, wait):
    try:
        return json.loads(await asyncio.wait_for(ws.recv(), wait))
    except TimeoutError:
        return None


async def _drive(ws, ran, until, ack):
    """Answer the client's side: run (record) each command, acknowledge it
    unless `ack(line, ran)` says no, until `until()`, then drain."""
    async with asyncio.timeout(10):
        while not until():
            event = await _recv(ws, 0.1)
            if event and event["type"] == "computer.commands":
                for c in event["data"]["cmds"]:
                    ran.append(c["line"])
                    if ack(c["line"], ran):
                        await send(ws, "computer.command.results", results=[dict(cmd_id=c["cmd_id"], at=1, ok=True)])
        while event := await _recv(ws, 0.3):
            if event["type"] == "computer.commands":
                ran.extend(c["line"] for c in event["data"]["cmds"])


async def act(monkeypatch, lines, ack=lambda line, ran: True):
    monkeypatch.setenv("FREEFALL_FAKE_ANSWERS", json.dumps({"risk": LOW, "step_done": 1.0}))
    ran = []
    async with client(decider="fake") as (ws, s):
        await send(ws, "ax.elements", **payload(REPORT, DELETE))
        await asyncio.sleep(0.05)
        work = asyncio.create_task(s.call("act", lines=lines))
        await _drive(ws, ran, work.done, ack)
        await work
    return ran


def not_the_move_back(line, ran):
    return not (line == "move 10 72" and ran.count(line) == 2)


# ------------------------------------------------ 5: a direct batch lets go
def test_an_act_batch_that_holds_the_mouse_lets_go_where_it_went_down(monkeypatch):
    ran = asyncio.run(act(monkeypatch, DRAG))
    assert ran == DRAG + ["move 10 72", "release mouse"], ran


def test_an_act_batch_that_releases_itself_sends_nothing_more(monkeypatch):
    lines = DRAG[:2] + ["move 20 72", "release mouse"]
    assert asyncio.run(act(monkeypatch, lines)) == lines


# ------------------------------------------------ 6: a stalled move back still gets its release
def test_a_stalled_move_back_is_followed_by_the_release(monkeypatch):
    fast_let_go(monkeypatch)
    ran = asyncio.run(act(monkeypatch, DRAG, ack=not_the_move_back))
    # The client runs lines in order: the button goes up after the move back.
    assert ran == DRAG + ["move 10 72", "release mouse"], ran


def test_a_stopped_task_with_a_stalled_move_back_still_sends_the_release(monkeypatch):
    fast_let_go(monkeypatch)
    monkeypatch.setenv("FREEFALL_FAKE_ANSWERS", json.dumps({"risk": LOW, "step_done": 0.0}))
    planner = FakeProvider(script=["\n".join(DRAG) + "\nwait 5000\n"])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)

    async def go():
        ran = []
        async with client(decider="fake") as (ws, s):
            await send(ws, "ax.elements", **payload(REPORT, DELETE))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="Tidy up.")
            stopping = []

            def ack(line, ran):
                if line == "move 70 74" and not stopping:
                    stopping.append(asyncio.create_task(s.stop()))  # Stop while the button is down
                return not_the_move_back(line, ran)

            await _drive(ws, ran, lambda: bool(stopping) and stopping[0].done(), ack)
        return ran

    ran = asyncio.run(go())
    assert ran[:3] == DRAG
    assert ran[3:] == ["move 10 72", "release mouse"], ran
