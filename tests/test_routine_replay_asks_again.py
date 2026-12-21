"""Release-lead checks for saved-task replay (#138, public #539).

Each replayed step goes through the safety gate as if it were new. A yes
given while recording or in an earlier replay is never reused: sends,
deletes, purchases, payments and sign-ins ask every time. Credentials are
never typed by a routine. Esc twice stops a replay before the next step.
"""

import asyncio
import json

import pytest

from freefall.providers.fake import FakeProvider
from freefall.tasks.routines import Routine
from test_routine_steps import BUTTON, FIELD
from test_routines import app

RISKY_BUTTONS = ["Send", "Delete", "Buy now", "Purchase", "Pay", "Place order", "Sign in", "Log in"]


def press(label):
    return dict(request="Finish this", target="FixtureApp", steps=[dict(action="press", role="AXButton", label=label)])


@pytest.mark.parametrize("label", RISKY_BUTTONS)
def test_every_replay_of_a_risky_press_asks_again(tmp_path, monkeypatch, label):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            client.frame(dict(BUTTON, n=4, title=label))
            await client.register(press(label))
            client.approve = True
            assert (await client.ask())["state"] == "done"
            assert len(client.data("confirm.request")) == 1
            assert client.lines == ["press #4"]

            # The same routine again: the earlier yes is not reused.
            client.frame(dict(BUTTON, n=4, title=label))
            client.approve = False
            assert (await client.ask())["state"] == "stopped"
            assert len(client.data("confirm.request")) == 2
            assert client.lines == ["press #4"]  # nothing new was posted

    asyncio.run(run())


def test_a_yes_given_while_recording_is_not_saved_and_replay_asks_again(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as first:
            planner = FakeProvider(script=['press #3\ndone "sent"\n'])
            monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
            first.approve = True
            done = await first.ask("Send the weekly report")
            assert len(first.data("confirm.request")) == 1
            saved = done["routine"]
            # Only the request, target and role/label steps: no verdict, approval or command line.
            assert set(saved) == {"request", "target", "steps"}
            assert saved["steps"] == [dict(action="press", role="AXButton", label="Send")]
            text = json.dumps(saved).lower()
            assert "approv" not in text and "confirm" not in text and "verdict" not in text and "#" not in text

        async with app(tmp_path, monkeypatch, mode="background") as second:
            await second.register(saved)
            second.approve = False
            assert (await second.ask())["state"] == "stopped"
            assert len(second.data("confirm.request")) == 1
            assert second.lines == []

    asyncio.run(run())


@pytest.mark.parametrize(
    "step",
    [
        dict(action="type", role="AXSecureTextField", label="Search", word=1),
        dict(action="type", role="AXTextField", label="Password", word=1),
        dict(action="type", role="AXTextField", label="Search", word=9),  # not a word of the request
    ],
)
def test_a_routine_cannot_type_credentials_or_its_own_text(step):
    with pytest.raises(ValueError):
        Routine.read(dict(request="search for Jev", target="FixtureApp", steps=[step]))


def test_a_search_field_that_became_secure_is_not_typed_into(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            planner = FakeProvider(script=['done "checked"'])
            monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
            await client.register()
            client.frame(dict(FIELD, role="AXSecureTextField"), BUTTON)
            await client.ask()
            assert not any(line.startswith("type") for line in client.lines)

    asyncio.run(run())


def test_esc_twice_during_a_replay_stops_before_the_next_step(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            await client.register()  # type into Search, then press Search
            client.reply = None  # hold the first step's acknowledgement
            await client.receive("input.text.append", text="run weekly report")
            await asyncio.wait_for(client.blocked.wait(), 2)
            assert client.lines == ['type #1 "Jev"']
            await client.receive("computer.input.nack", scope="escape", cmd_ids=[], released=[])
            assert client.session.job.cancelled()
            await asyncio.sleep(0.05)
            assert client.lines == ['type #1 "Jev"']  # the press never went out
            assert client.data("task.updated")[-1]["state"] == "stopped"

    asyncio.run(run())


def test_a_step_stopped_before_it_was_sent_ends_the_replay(tmp_path, monkeypatch):
    """A stop that lands between the gate and the send leaves the line unsent:
    the replay must not move on to the next step or report done (public #1219)."""
    from freefall.act.executor import ExecResult
    from freefall.brain.loop import STOPPED_BEFORE_SEND
    from freefall.server.dispatch import WireSink

    real = WireSink.execute
    stopped = []

    async def execute(self, cmd, frame):
        if not stopped:
            stopped.append(cmd)
            return ExecResult(cmd, error=STOPPED_BEFORE_SEND)
        return await real(self, cmd, frame)

    monkeypatch.setattr(WireSink, "execute", execute)

    async def run():
        async with app(tmp_path, monkeypatch) as client:
            await client.register()  # type into Search, then press Search
            done = await client.ask()
            assert done["state"] == "stopped"
            assert [e["code"] for e in client.data("error")] == ["stopped"]
            assert [c.raw for c in stopped] == ['type #1 "Jev"']
            assert client.lines == []  # the press never ran after the unsent type

    asyncio.run(run())
