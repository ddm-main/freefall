"""public #1226 (reported by @PrathameshKulkarni2k4): on Windows, Background
mode bound to Notepad planned its steps, then stopped with "max_turns:
Stopped after 6 turns without finishing", raising max_turns changed nothing,
and the client printed no command results.

A planner that opens Notepad with `press win+r` writes a system shortcut,
which Background mode refuses in the brain: the line and the rest of its turn
never reach the client. A refused line was never recorded as an action, so the
repeat guard saw an empty turn every time and the run used up every turn. Now
a run whose every line was refused for REFUSED_TURNS_LIMIT turns in a row
stops as stuck, with a reason that says nothing ran.

No TCP, model or OS input: real WebSocket frames against a fake planner.
"""

import asyncio
import json

from brain_host import as_brain_host
from test_background_recovery import planner
from test_server import ack, client, send, until

from freefall.brain.loop import REFUSED_TURNS_LIMIT

OPEN_NOTEPAD = ["press win+r", 'type "notepad"', "press enter", 'type "hello"']


def test_a_planner_that_only_writes_refused_lines_stops_early(monkeypatch):
    as_brain_host(monkeypatch, "windows")
    seen = []
    planner(monkeypatch, [OPEN_NOTEPAD] * 12, seen)
    sent = []

    async def run():
        async with client("background", platform="windows", target_app="Notepad", capture="app") as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            s.cfg.max_turns = 12
            await send(ws, "input.text.append", text="open Notepad and type hello")
            while True:
                msg = json.loads(await asyncio.wait_for(ws.recv(), 10))
                if msg["type"] == "computer.commands":
                    sent.extend(msg["data"]["cmds"])
                if msg["type"] == "error":
                    error = msg["data"]
                if msg["type"] == "task.updated" and msg["data"]["state"] != "active":
                    return error, msg["data"]

    error, task = asyncio.run(run())
    assert sent == []  # nothing was ever sent to the client
    assert len(seen) == REFUSED_TURNS_LIMIT < 12
    assert error["code"] == "stuck"
    assert "refused" in error["message"] and "nothing ran" in error["message"]
    assert "notepad" not in error["message"].lower()  # no model text in the reason
    assert task["state"] == "stopped"


def test_a_turn_that_runs_a_line_resets_the_count(monkeypatch):
    as_brain_host(monkeypatch, "windows")
    seen = []
    refused = ["press win+r"]
    planner(monkeypatch, [refused, refused, ["click 10 10"]] + [refused] * 9, seen)

    async def run():
        async with client("background", platform="windows", target_app="Notepad", capture="app") as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            s.cfg.max_turns = 12
            await send(ws, "input.text.append", text="write a note in Notepad")
            click = (await until(ws, "computer.commands"))["cmds"][0]
            assert click["line"] == "click 10 10"
            await ack(ws, click)
            while True:  # the click's turn waits for the screen to settle first
                msg = json.loads(await asyncio.wait_for(ws.recv(), 20))
                if msg["type"] == "error":
                    return msg["data"]

    error = asyncio.run(run())
    # Two refused turns, a turn that ran a click, then the limit counted afresh.
    assert len(seen) == 3 + REFUSED_TURNS_LIMIT
    assert error["code"] == "stuck"
