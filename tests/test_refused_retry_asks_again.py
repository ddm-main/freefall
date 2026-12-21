"""Public #391 + #416: a refused action that the planner retries asks the user again.

Background mode, a line the gate always asks about (cmd+delete). The user
writes the same line again. The retry must ask again (no remembered yes, no
repeat skip), and a no on the retry stops the task without posting anything.
An early step_done of 0.95 must not end the task after the refusal (#391).
A third identical copy after two refusals is skipped by the repeat guard:
never asked, never posted, and the task ends.
"""

import asyncio
import json

import pytest

from freefall.decide.fake import FakeDecider
from brain_host import as_brain_host
from test_background_recovery import planner, refuse
from test_server import DELETE, ack, client, send, until


async def answer(ws, approved):
    q = await until(ws, "confirm.request")  # fails if a command is posted before the question
    await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=approved)


async def to_the_end(ws, timeout=20):
    """Ack every posted command until the task ends; return (end state, posted lines, questions)."""
    posted, asked = [], 0
    async with asyncio.timeout(timeout):
        while True:
            e = json.loads(await ws.recv())
            kind, data = e["type"], e["data"]
            if kind == "confirm.request":
                asked += 1
            elif kind == "computer.commands":
                for c in data["cmds"]:
                    posted.append(c["line"])
                    await ack(ws, c)
            elif kind == "task.updated" and data.get("state") in ("done", "stopped"):
                return data["state"], posted, asked


def run_task(monkeypatch, turns, step_done, script):
    seen = []
    planner(monkeypatch, turns, seen)
    monkeypatch.setattr("freefall.server.session.get_decider", lambda *_: FakeDecider({"step_done": step_done}))

    async def run():
        async with client("background", platform="macos") as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "input.text.append", text="delete the selected file")
            return await script(ws)

    return asyncio.run(run()), seen


async def approve_then_refuse(ws):
    await answer(ws, True)
    first = (await until(ws, "computer.commands"))["cmds"][0]
    assert first["line"] == DELETE
    await refuse(ws, first, "element_disabled")


@pytest.mark.parametrize("step_done", [0.95, 0.1])
def test_a_no_on_the_retry_stops_the_task(monkeypatch, step_done):
    as_brain_host(monkeypatch, "macos")

    # 0.95: an early step_done would pass (#391 must still give the retry); 0.1: it would not.
    async def script(ws):
        await approve_then_refuse(ws)
        await answer(ws, False)  # the retry asks again; the user says no
        return await to_the_end(ws)

    (state, posted, asked), seen = run_task(monkeypatch, [[DELETE], [DELETE], ['done "deleted"']], step_done, script)
    assert state == "stopped" and posted == [] and asked == 0
    assert len(seen) == 2  # no third planner turn after the no
    assert "did not run (element_disabled)" in seen[1][1]


def test_a_yes_on_the_retry_runs_it(monkeypatch):
    as_brain_host(monkeypatch, "macos")

    async def script(ws):
        await approve_then_refuse(ws)
        await answer(ws, True)
        return await to_the_end(ws)

    (state, posted, asked), seen = run_task(monkeypatch, [[DELETE], [DELETE], ['done "deleted"']], 0.95, script)
    assert state == "done" and posted[0] == DELETE and DELETE not in posted[1:] and asked == 0


def test_a_third_identical_attempt_is_neither_asked_nor_posted(monkeypatch):
    as_brain_host(monkeypatch, "macos")

    async def script(ws):
        await approve_then_refuse(ws)
        await approve_then_refuse(ws)  # the retry asked again
        return await to_the_end(ws)

    (state, posted, asked), _ = run_task(monkeypatch, [[DELETE], [DELETE], [DELETE]], 0.1, script)
    assert state == "stopped" and posted == [] and asked == 0
