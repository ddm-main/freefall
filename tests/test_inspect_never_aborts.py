"""`inspect` never aborts the turn (public #938).

Background, Calculator: turn 2 began with `inspect 250 120 88 60` then
`done "..."`. The screen had changed since the turn's frame (more than 1.5 s
earlier), so the stale-target check meant for clicks failed the inspect with
`stale_target`, the brain counted it as a rejected command, interrupted the
turn and dropped the `done`. The model then typed the calculation again and
the run ended at max_turns with a corrupted result.

`inspect` posts no input and crops its zoom from the turn's own frame, so a
changed screen cannot make it act on the wrong thing: it is not stale-checked,
and an `inspect` the client still fails is fed back to the model without
interrupting the turn (like a drawing the client could not show).
"""

import asyncio
from io import BytesIO

from PIL import Image

from freefall.commands import parse_line
from freefall.providers.fake import FakeProvider
from freefall.server.dispatch import stale
from freefall.types import Frame

from test_server import ack, client, send, until


def jpeg(color: str) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (400, 300), color).save(buf, "JPEG")
    return buf.getvalue()


def test_a_changed_screen_does_not_make_inspect_stale():
    old = Frame(jpeg("white"), 400, 300, 3.312, seq=5)
    new = Frame(jpeg("black"), 400, 300, 5.531, seq=6)
    now = 6.015  # the #938 timings: dispatched 2.7 s after the turn's frame
    # The same frames make a click stale: the setup is the #938 case.
    assert stale(parse_line("click 250 120"), old, new, now)
    assert not stale(parse_line("inspect 250 120 88 60"), old, new, now)


def test_a_failed_inspect_is_feedback_and_the_turn_goes_on(monkeypatch):
    planner = FakeProvider(script=['inspect 2 3 40 30\ndone "it shows 5,332,114"\n', 'done "second turn"'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)

    async def run():
        async with client() as (ws, s):
            await send(ws, "input.text.append", text="check the result")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"].startswith("inspect")
            await ack(ws, c, False)  # the client fails it with stale_target
            c = (await until(ws, "computer.commands"))["cmds"][0]
            # The same turn's `done` runs; no new turn, no interrupt.
            assert c["line"] == 'done "it shows 5,332,114"', c
            await ack(ws, c)
            done = await until(ws, "task.updated", state="done")
            assert len(planner.calls) == 1, "a second turn was planned"
            return done

    asyncio.run(run())
