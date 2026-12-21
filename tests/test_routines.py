"""A synthetic app drives real session jobs. No WebSocket, capture, input or model service."""

import asyncio
import json
from contextlib import asynccontextmanager

import pytest

from freefall.config import Config
from freefall.decide.fake import FakeDecider
from freefall.providers.fake import FakeProvider
from freefall.server.session import HEADER, Session
from freefall.telemetry import read_run
from test_protocol_spec import client_says, envelope, errors, jpeg
from test_routine_steps import BUTTON, FIELD, SEND, search, table


class App:
    def __init__(self, tmp_path):
        self.events = []
        self.sent = []
        self.commands = []
        self.approve = True
        self.reply = {"ok": True}
        self.after = None
        self.blocked = asyncio.Event()
        self.session = Session(
            Config(
                provider="fake",
                decider="fake",
                data_dir=str(tmp_path),
                app_response_timeout_s=0.1,
                log_sessions=True,
                runs_dir=str(tmp_path / "logs"),
                stt="fake:Run weekly report.",
            ),
            self,
        )

    async def receive(self, kind, **data):
        await client_says(self.session, kind, self.sent, **data)

    async def send(self, message):
        event = json.loads(message)
        self.events.append(event)
        data = event["data"]
        if event["type"] == "computer.commands":
            cmd = data["cmds"][0]
            self.commands.append(cmd)
            if self.after:
                self.after = self.after(self)
            if self.reply is None:
                self.blocked.set()
                return
            reply, self.reply = self.reply, {"ok": True}
            await self.receive("computer.command.results", results=[dict(cmd_id=cmd["cmd_id"], at=0.5, **reply)])
        elif event["type"] == "confirm.request":
            if self.approve is None:
                self.blocked.set()
                return
            await self.receive("confirm.reply", confirm_id=data["confirm_id"], approved=self.approve)

    def frame(self, *elements):
        seq = self.session.ring.seq + 1
        # A post-Esc frame must be strictly later, even on a coarse Windows clock.
        self.session.clock.t0_mono -= 0.05
        self.session.media(HEADER.pack(1, 0.1, seq) + jpeg())
        self.session.elements.put(table(*elements, seq=seq))

    def data(self, kind):
        return [e["data"] for e in self.events if e["type"] == kind]

    @property
    def lines(self):
        return [c["line"] for c in self.commands]

    async def register(self, plan=None, name="weekly report"):
        plan = plan or search().candidate("done").payload()
        await self.receive("routines.set", routines=[dict(name=name, plan=plan)])

    async def ask(self, text="run weekly report", **kwargs):
        await self.receive("input.text.append", text=text, **kwargs)
        await asyncio.wait_for(self.session.job, timeout=4)
        return self.data("task.updated")[-1]


@asynccontextmanager
async def app(tmp_path, monkeypatch, *, mode="dry-run", enabled=True):
    def unexpected(*args):
        pytest.fail("a clean replay must not construct a planner")

    monkeypatch.setattr("freefall.server.session.get_provider", unexpected)
    monkeypatch.setattr("freefall.server.session.get_decider", lambda *_: FakeDecider({"step_done": 1.0}))
    client = App(tmp_path)
    try:
        await client.session.create(
            dict(mode=mode, modes=[mode], target_app="FixtureApp", capabilities=["routines"] if enabled else [])
        )
        client.frame(FIELD, BUTTON, SEND)
        yield client
        for event in client.events:
            assert not errors(event), errors(event)
    finally:
        await client.session.close()


def test_save_then_replay_uses_the_current_elements_and_zero_planner_requests(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as first:
            planner = FakeProvider(script=['type #1 "Jev"\npress #2\ndone "searched"\n'])
            monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
            done = await first.ask("search for Jev")
            assert len(planner.calls) == 1
            assert any(e["type"] == "turn" for e in read_run(first.session.telemetry.path))
            assert done["state"] == "done" and done["routine"] == search().candidate("done").payload()
            assert first.data("session.created")[0]["routines"] is True

        async with app(tmp_path, monkeypatch) as second:
            await second.register(done["routine"])
            second.frame(dict(FIELD, n=9), dict(BUTTON, n=7))
            second.after = lambda client: client.frame(dict(BUTTON, n=8))
            replay = await second.ask(" RUN   Weekly Report ")
            assert replay["state"] == "done" and "routine" not in replay
            assert second.lines == ['type #9 "Jev"', "press #8"]
            assert [c["element"]["table"] for c in second.commands] == ["table2", "table3"]
            assert all(c["mode"] == "dry-run" for c in second.commands)
            assert len(second.data("computer.safety.finished")) == len(second.data("clock.report")) == 2
            events = read_run(second.session.telemetry.path)
            assert [e["type"] for e in events] == ["task_start", "run_done"]
            assert events[-1]["turns"] == 0 and events[-1]["commands"] == 2
            assert len(planner.calls) == 1

    asyncio.run(run())


def test_changed_label_hands_only_the_remaining_work_to_normal_planning(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            planner = FakeProvider(script=['press #5\ndone "found"\n'])
            monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
            await client.register()
            client.after = lambda app: app.frame(dict(BUTTON, n=5, title="Find"))
            done = await client.ask()
            assert done["state"] == "done" and "routine" not in done
            assert client.lines == ['type #1 "Jev"', "press #5", 'done "found"']
            assert len(planner.calls) == 1
            prompt = planner.calls[0]["messages"][1].content
            assert "search for Jev" in prompt and "1 of 2 actions already completed" in prompt
            assert "Find" in prompt
            assert "actions already completed" not in client.session.telemetry.path.read_text()

    asyncio.run(run())


def send_plan():
    return dict(request="Send this", target="FixtureApp", steps=[dict(action="press", role="AXButton", label="Send")])


@pytest.mark.parametrize("approved", [True, False])
def test_confirm_each_send_and_never_replan_denial(tmp_path, monkeypatch, approved):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            await client.register(send_plan())
            client.approve = approved
            done = await client.ask()
            assert len(client.data("confirm.request")) == 1
            assert "Send" in client.data("confirm.request")[0]["summary"]
            assert done["state"] == ("done" if approved else "stopped")
            assert client.lines == (["press #3"] if approved else [])
            if approved:
                assert client.commands[0]["mode"] == "background"

    asyncio.run(run())


@pytest.mark.parametrize("waiting", ["confirmation", "ack"])
def test_escape_and_busy_during_replay(tmp_path, monkeypatch, waiting):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            if waiting == "confirmation":
                client.approve = None
            else:
                client.reply = None
            await client.register(send_plan())
            await client.receive("input.text.append", text="run weekly report")
            await asyncio.wait_for(client.blocked.wait(), 2)
            with pytest.raises(ValueError, match="busy"):
                await client.session.start("run weekly report", user=True)
            await client.receive("computer.input.nack", scope="escape", cmd_ids=[], released=[])
            assert client.session.job.cancelled() and not client.session.pending
            assert client.data("task.updated")[-1]["state"] == "stopped"
            assert client.lines == ([] if waiting == "confirmation" else ["press #3"])
            client.approve, client.reply = True, {"ok": True}
            client.frame(SEND)
            assert (await client.ask())["state"] == "done"

    asyncio.run(run())


def test_missing_ack_is_not_a_reason_to_repeat_an_action(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            await client.register()
            client.reply = {"ok": False, "error": "no acknowledgement"}
            assert (await client.ask())["state"] == "stopped"
            assert client.lines == ['type #1 "Jev"']

    asyncio.run(run())


def test_guide_target_capture_and_consent_remain_boundaries(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="guide") as client:
            await client.register()
            with pytest.raises(ValueError):
                await client.ask()
            client.session.modes.add("drive")
            with pytest.raises(ValueError, match="consent"):
                await client.session.start("run weekly report", mode="drive", user=True)
            client.session.mode = "dry-run"
            client.session.capture_mode = "screen"
            with pytest.raises(ValueError):
                await client.ask()
            client.session.capture_mode = "app"
            client.session.target_app = "Other"
            with pytest.raises(ValueError):
                await client.ask()
            assert not client.commands

    asyncio.run(run())


def test_no_implicit_access_by_history_or_mcp_and_no_cross_session_catalog(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            await client.register()
            planner = FakeProvider(script=['done "ordinary task"'])
            monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
            assert "routine" not in await client.ask(replay=True)
            await client.session.call("run_task", text="run weekly report", user=True)
            await client.session.job
            assert len(planner.calls) == 2 and all(line.startswith("done ") for line in client.lines)
            await client.receive("routines.set", routines=[])
            assert client.session.routines == {}
        async with app(tmp_path, monkeypatch, enabled=False) as other:
            assert not other.session.routines and "routines" not in other.data("session.created")[0]
            with pytest.raises(ValueError):
                await other.register()

    asyncio.run(run())


def test_bad_registration_is_atomic_and_no_client_can_upload_command_lines(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            await client.register()
            good = dict(name="other", plan=send_plan())
            with pytest.raises(ValueError):
                await client.receive("routines.set", routines=[good, dict(good, name=" OTHER ")])
            bad = dict(name="bad", plan=send_plan())
            bad["plan"]["steps"][0]["line"] = "press #3"
            assert errors(envelope("routines.set", {"routines": [bad]}))
            with pytest.raises(ValueError):
                await client.session.receive(json.dumps(envelope("routines.set", {"routines": [bad]})))
            assert list(client.session.routines) == ["weekly report"]
            assert not client.commands

    asyncio.run(run())


def test_spoken_request_resolves_a_new_name_and_empty_registration_removes_it(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            await client.register(name="old name")
            await client.register()
            assert list(client.session.routines) == ["weekly report"]
            await client.session.listen(b"\x00\x30" * 24000)
            await client.session.job
            assert client.lines == ['type #1 "Jev"', "press #2"]
            await client.receive("routines.set", routines=[])
            assert not client.session.routines

    asyncio.run(run())


def test_stale_refusal_uses_the_new_frame_and_replans_instead_of_skipping(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            planner = FakeProvider(script=['done "checked the current screen"'])
            monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
            await client.register()
            client.reply = {"ok": False, "error": "stale_target"}
            client.after = lambda app: app.frame(dict(BUTTON, n=5, title="Replacement"))
            done = await client.ask()
            assert done["state"] == "done" and len(planner.calls) == 1
            assert client.lines == ['type #1 "Jev"', 'done "checked the current screen"']
            prompt = planner.calls[0]["messages"][1].content
            assert "0 of 2 actions already completed" in prompt and "Replacement" in prompt

    asyncio.run(run())


def test_privacy_stop_does_not_dispatch_or_replan(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            from types import SimpleNamespace

            await client.register()
            client.session.frame_guard = SimpleNamespace(tripped=True)
            assert (await client.ask())["state"] == "stopped"
            assert not client.commands

    asyncio.run(run())


def test_blocked_or_sensitive_tasks_do_not_offer_save(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            planner = FakeProvider(script=['press #3\ndone "sent"', 'type #1 "Jev"\ndone "entered"'])
            monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
            client.approve = False
            failed = await client.ask("Send this")
            assert failed["state"] == "stopped" and "routine" not in failed
            await client.receive("task.finish", task_id=failed["task_id"])
            assert "routine" not in client.data("task.updated")[-1]
            client.approve = True
            client.frame(dict(FIELD, placeholder="Password"))
            done = await client.ask("search for Jev")
            assert done["state"] == "done" and "routine" not in done

    asyncio.run(run())


def test_explicit_run_never_plans_a_deleted_name_or_a_history_title(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            with pytest.raises(ValueError, match="unknown routine"):
                await client.ask(routine_only=True)
            await client.register()
            with pytest.raises(ValueError, match="unknown routine"):
                await client.ask("run weekly report.", routine_only=True)
            with pytest.raises(ValueError, match="unknown routine"):
                await client.ask(routine_only=True, replay=True)
            assert (await client.ask(routine_only=True))["state"] == "done"
            assert client.lines == ['type #1 "Jev"', "press #2"]

    asyncio.run(run())


def test_private_app_fixture_search_and_result_after_a_clean_approved_run(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            await client.register()
            result = []

            def fixture(app):
                # An in-memory stand-in for FixtureApp's search field and button.
                query = json.loads(app.lines[0].split(" ", 2)[2])
                app.frame(dict(BUTTON, n=7, x=30), dict(FIELD, value=query))

                def submit(app):
                    assert app.lines[-1] == "press #7"
                    result.append(f"Results for {query}")

                return submit

            client.after = fixture
            done = await client.ask()
            assert done["state"] == "done" and result == ["Results for Jev"]
            assert len(client.data("computer.safety.finished")) == 2
            assert not any(e["type"] == "turn" for e in read_run(client.session.telemetry.path))

    asyncio.run(run())


def test_coordinate_gestures_record_the_element_without_repeating_pixels(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            planner = FakeProvider(script=['click 95 13\nrightclick 95 14\ndone "finished"'])
            monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
            done = await client.ask("Inspect the search menu")
            assert done["routine"]["steps"] == [
                dict(action="press", role="AXButton", label="Search"),
                dict(action="plan", role="AXButton", label="Search"),
            ]

    asyncio.run(run())


HELD = "frame held: focused password field has no bounds"


def test_replay_resolves_its_first_step_on_a_frame_from_after_the_hold(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            await client.register()
            state = dict(held=[], frontmost_app=None, pointer={"x": 1, "y": 1})
            await client.receive("client.state", frames_held=HELD, frames_held_since=1.0, **state)
            await client.receive("input.text.append", text="run weekly report")
            await asyncio.sleep(0.3)
            assert client.commands == []  # not resolved on the frame from before the hold
            await client.receive("client.state", **state)
            client.frame(dict(FIELD, n=9), dict(BUTTON, n=7))
            client.after = lambda c: c.frame(dict(BUTTON, n=8))
            await asyncio.wait_for(client.session.job, timeout=4)
            assert client.lines == ['type #9 "Jev"', "press #8"]

    asyncio.run(run())


# A stop that lands during one of the replay's waits (public #1218, #1219).
# Each ends the replay as stopped: no planner takes over (`app` fails on one),
# nothing more is sent, and the task is reported as stopped, never done or failed.


def stop(brain, how):
    if how == "killswitch":
        brain.killswitch.trigger("Esc twice")
    else:
        brain.interrupted.set()


def assert_stopped(client, lines):
    assert client.data("task.updated")[-1]["state"] == "stopped"
    assert [e["code"] for e in client.data("error")] == ["stopped"]
    assert client.lines == lines


@pytest.mark.parametrize("how", ["killswitch", "interrupt"])
def test_a_stop_during_the_frame_hold_ends_the_replay_as_stopped(tmp_path, monkeypatch, how):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            await client.register()
            state = dict(held=[], frontmost_app=None, pointer={"x": 1, "y": 1})
            await client.receive("client.state", frames_held=HELD, frames_held_since=1.0, **state)
            await client.receive("input.text.append", text="run weekly report")
            await asyncio.sleep(0.2)
            assert client.session.planning is not None
            stop(client.session.planning, how)
            # The hold ends with a frame no step resolves on: without the check
            # after the wait, an interrupt handed off to a new planner.
            await asyncio.sleep(0.2)
            await client.receive("client.state", **state)
            client.frame(dict(BUTTON, n=9, title="Unrelated"))
            await asyncio.wait_for(client.session.job, timeout=4)
            assert_stopped(client, [])

    asyncio.run(run())


@pytest.mark.parametrize("how", ["killswitch", "interrupt"])
def test_a_stop_during_the_element_table_wait_ends_the_replay_as_stopped(tmp_path, monkeypatch, how):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            await client.register()
            # A frame with no element table yet: the replay waits for one.
            seq = client.session.ring.seq + 1
            client.session.clock.t0_mono -= 0.05
            client.session.media(HEADER.pack(1, 0.1, seq) + jpeg())
            await client.receive("input.text.append", text="run weekly report")
            await asyncio.sleep(0.05)
            assert client.session.planning is not None
            stop(client.session.planning, how)
            await asyncio.wait_for(client.session.job, timeout=4)
            assert_stopped(client, [])

    asyncio.run(run())


@pytest.mark.parametrize("how", ["killswitch", "interrupt"])
def test_a_stop_during_the_next_frame_wait_ends_the_replay_as_stopped(tmp_path, monkeypatch, how):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            await client.register()  # type into Search, then press Search
            ring = client.session.ring
            real = ring.wait_for

            async def wait_for(predicate, timeout, poll=None):
                # The first line was sent and acknowledged: the replay now
                # waits for the frame after it (none comes). Stop in that wait.
                if client.commands:
                    stop(client.session.planning, how)
                return await real(predicate, timeout, poll)

            monkeypatch.setattr(ring, "wait_for", wait_for)
            await client.ask()
            assert_stopped(client, ['type #1 "Jev"'])

    asyncio.run(run())
