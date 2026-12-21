"""public #1226: "Task failed: KeyError: 'cmd_id'" on Windows with Gemini.

A line the brain refuses before it gets a command id (in Background mode a
system shortcut such as `press win+r`, which a planner may write for "open
Notepad") still gets an app-response watcher outside dry-run. Once the screen
changed, report_updates re-sent its clock and indexed timing.extra["cmd_id"],
which a refused line never has, and the task crashed. Such a line is now not
reported (the client never ran it). A results message with an entry that has
no cmd_id is skipped entry by entry instead of rejecting the whole batch.

No TCP, model or OS input: real WebSocket frames against a fake planner.
"""

import asyncio
from types import SimpleNamespace

from brain_host import as_brain_host
from test_background_recovery import planner
from test_server import ack, client, frame, send, until

from freefall.clock import ActionTiming
from freefall.server.dispatch import SessionBrain


def test_a_refused_shortcut_with_a_changed_screen_does_not_crash_the_task(monkeypatch):
    as_brain_host(monkeypatch, "windows")
    seen = []
    planner(monkeypatch, [["press win+r"], ['done "opened"']], seen)

    async def run():
        async with client("background", platform="windows") as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "input.text.append", text="open Notepad and type hello")
            # win+r is refused in the brain: no computer.commands for it, and
            # the next turn's line comes first.
            done = (await until(ws, "computer.commands"))["cmds"][0]
            assert done["line"] == 'done "opened"'
            # The screen changes while win+r's app-response watcher still waits
            # (app_response_timeout_s), so the refused line gets a response time.
            await ws.send(frame(seq=18, color="black"))
            await send(ws, "media.frame.meta", seq=18, display=7)
            await asyncio.sleep(0.3)
            await ack(ws, done)
            await until(ws, "task.updated", state="done")
            assert not s.stopped

    asyncio.run(run())
    assert len(seen) == 2
    assert "win+r" in seen[1][1] and "refused" in seen[1][1]


def test_report_skips_a_line_that_never_got_a_command_id():
    sent = []

    async def emit(kind, **data):
        sent.append((kind, data))

    brain = SimpleNamespace(executor=SimpleNamespace(s=SimpleNamespace(emit=emit)))
    refused = ActionTiming(1, 1, "press win+r", 0.0, 0.1, 0.1, 0.1, 0.2)
    refused.app_response_t = 0.5
    ran = ActionTiming(1, 2, "click 4 6", 0.0, 0.1, 0.1, 0.1, 0.2)
    ran.app_response_t = 0.6
    ran.extra["cmd_id"] = "c_000000000001"
    brain.timings = [refused, ran]
    brain.report = lambda t: SessionBrain.report(brain, t)
    asyncio.run(SessionBrain.report_updates(brain))
    assert [data["cmd_id"] for kind, data in sent if kind == "clock.report"] == ["c_000000000001"]


def test_a_result_without_a_command_id_is_skipped_not_the_batch(monkeypatch):
    as_brain_host(monkeypatch, "windows")
    planner(monkeypatch, [['done "ok"']], [])

    async def run():
        async with client("background", platform="windows") as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "input.text.append", text="say ok")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            results = [{"ok": True, "at": 1}, "not a result", {"cmd_id": c["cmd_id"], "at": 1, "ok": True}]
            await send(ws, "computer.command.results", results=results)
            await until(ws, "task.updated", state="done")
            assert not s.stopped

    asyncio.run(run())
