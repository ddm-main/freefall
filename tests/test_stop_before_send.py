"""Stop is honoured right before every send (#127).

The brain checked the kill switch and `interrupted` only on entry to
`_dispatch`. A stop that landed while the line waited for the gate (a decider
call, a confirmation the user answered, the fast path's re-check after AX
focus failed) still sent it. Now a stopped run sends nothing more, the line
is recorded as skipped (not as failed or denied, so an interrupt stays an
interrupt) and the re-check gets the same `_plan` keywords as the first
check. These only make stopping stricter. No model calls, no OS input.

In the CLI the user answers a confirmation at the terminal, and the input
monitor sees those keys ("user key_down"): they are the answer, not a
takeover, so the approved line is still sent. The kill switch and a mouse
takeover still skip it (public #327 by Theskr142 found the same case).
"""

import asyncio
import time

import pytest

from freefall.act.executor import Executor, ExecResult
from freefall.act.quartz import DryRunBackend
from freefall.brain import Brain, BrainConfig
from freefall.brain.loop import ANSWER_GRACE_S, RETURN_KEYCODES, ActionTiming
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.commands import parse_line
from freefall.decide.fake import FakeDecider
from freefall.elements import parse_table
from coarse_clock import as_windows_clock
from freefall.providers.fake import FakeProvider
from freefall.safety.gate import AX_FOCUS_FAILED, SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.types import Frame

from brain_host import as_brain_host
from test_brain import DISPLAY
from test_elements import FIELD, payload


@pytest.fixture(autouse=True)
def macos_brain(monkeypatch):
    as_brain_host(monkeypatch, "macos")  # the gate below is a macOS gate


class Gate(SafetyGate):
    """Records each assess call's keywords and runs `hook(kw)` inside it."""

    def __init__(self, *a, hook=None, **kw):
        super().__init__(*a, **kw)
        self.calls: list[dict] = []
        self.hook = hook

    async def assess(self, cmd, frame=None, context="", **kw):
        self.calls.append(kw)
        if self.hook is not None:
            self.hook(kw)
        return await super().assess(cmd, frame, context, **kw)


class Sink(Executor):
    """Records every line sent; an `ax_only` line fails AX focus like a
    field that refuses it."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.sent: list[tuple[str, bool]] = []

    async def execute(self, cmd, frame):
        self.sent.append((cmd.raw, bool(cmd.args.get("ax_only"))))
        if cmd.args.get("ax_only"):
            return ExecResult(cmd, error=AX_FOCUS_FAILED)
        return await super().execute(cmd, frame)


def build(hook=None, risk=0, confirm=None, app_client=False):
    clock = SessionClock()
    ring = FrameRing()
    ring.push(Frame(b"\xff\xd8jpeg", 1280, 831, clock.now(), display=DISPLAY))
    ks = KillSwitch()
    decider = FakeDecider({"risk": risk, "step_done": 0.9})
    gate = Gate(decider, platform="macos", hook=hook, confirm=confirm, live=confirm is not None)
    sink = Sink(DryRunBackend(), clock, ks)
    brain = Brain(
        provider=FakeProvider(script='done "x"\n'),
        decider=decider,
        ring=ring,
        executor=sink,
        gate=gate,
        clock=clock,
        killswitch=ks,
        config=BrainConfig(max_turns=1, platform="macos", app_client=app_client),
        printer=lambda msg: None,
    )
    brain.table = parse_table(payload(FIELD))
    brain.task = "Search for Jev"
    return brain, gate, sink, ks


def dispatch(brain, line):
    cmd = parse_line(line, elements=brain.table) if "#" in line else parse_line(line)
    frame = brain.ring.newest()
    t = ActionTiming(1, 1, cmd.raw, frame.t, frame.t, frame.t, frame.t, frame.t)
    asyncio.run(brain._dispatch(cmd, t, frame))
    return t


def stop_on(brain, how):
    if how == "stop":
        brain.killswitch.trigger("Stop")
    else:
        brain.interrupted.set()


# ------------------------------------------------ the fast path's re-check
@pytest.mark.parametrize("how", ["stop", "interrupt"])
def test_a_stop_during_the_recheck_sends_nothing_again(how):
    holder = {}

    def hook(kw):
        if kw.get("allow_fast") is False:  # the re-check after AX focus failed
            stop_on(holder["brain"], how)

    brain, gate, sink, ks = build(hook)
    holder["brain"] = brain
    t = dispatch(brain, 'type #1 "Jev"')
    assert sink.sent == [('type #1 "Jev"', True)]  # the ax_only try, never the re-send
    assert t.extra["skipped"] == "interrupted" and "error" not in t.extra
    assert brain.confirmed[-1].endswith("(skipped: interrupted)")
    assert brain.timings[-1] is t
    if how == "interrupt":
        assert not ks.stopped  # an interrupt stays an interrupt


def test_without_a_stop_the_recheck_still_resends():
    brain, gate, sink, _ = build()
    dispatch(brain, 'type #1 "Jev"')
    assert sink.sent == [('type #1 "Jev"', True), ('type #1 "Jev"', False)]


def test_the_recheck_gets_the_same_plan_keywords():
    # An element line plans no targets of its own (it carries its element),
    # so give the plan one: the re-check must see exactly what the first
    # check saw, and `_plan` must run once (it advances the planned state).
    brain, gate, sink, _ = build()
    planned = []
    real_plan = brain._plan

    def plan(cmd):
        out = dict(real_plan(cmd), targets=[{"role": "AXTextField", "title": "Search"}])
        planned.append(out)
        return out

    brain._plan = plan
    dispatch(brain, 'type #1 "Jev"')
    first, again = gate.calls
    assert again.pop("allow_fast") is False
    assert len(planned) == 1 and first == again == planned[0]
    assert set(first) == {"targets", "held", "app"}


# ------------------------------------------------ the normal path
@pytest.mark.parametrize("how", ["stop", "interrupt"])
def test_a_stop_between_dispatch_entry_and_post_sends_nothing(how):
    holder = {}
    brain, gate, sink, ks = build(lambda kw: stop_on(holder["brain"], how))
    holder["brain"] = brain
    t = dispatch(brain, "click 10 10")
    assert sink.sent == [] and t.extra["skipped"] == "interrupted"
    assert t.extra["verdict"] == "allow"  # not a denial: nothing reads it as a refused line


def test_a_yes_given_after_stop_sends_nothing():
    # The confirmation was open when the user pressed Stop, then said yes.
    holder = {}

    async def confirm(cmd, verdict):
        holder["brain"].killswitch.trigger("Stop")
        return True

    brain, gate, sink, _ = build(risk=4, confirm=confirm)
    holder["brain"] = brain
    t = dispatch(brain, "click 10 10")
    assert sink.sent == [] and t.extra["skipped"] == "interrupted"


def test_a_stop_that_lands_during_a_hold_mouse_gate_leaves_the_button_up():
    brain, gate, sink, _ = build()
    dispatch(brain, "move 10 10")
    gate.hook = lambda kw: stop_on(brain, "stop")
    t = dispatch(brain, "hold mouse")
    assert sink.sent == [("move 10 10", False)] and t.extra["skipped"] == "interrupted"
    assert "mouse" not in brain._planned_held and brain._held_at is None


def test_the_let_go_after_a_stop_still_runs():
    # `_releasing` (the move back and release at the end of a run) is not a
    # line the stop skips.
    holder = {}
    brain, gate, sink, _ = build(lambda kw: stop_on(holder["brain"], "stop"))
    holder["brain"] = brain
    brain.killswitch.trigger("Stop")
    brain._releasing = True
    dispatch(brain, "move 10 10")
    assert sink.sent == [("move 10 10", False)]


# ------------------------------------------------ the terminal confirmation
def answer_with(holder, *reasons, stop=False):
    """A confirm hook that types its answer: the CLI monitor reports each key
    as an interrupt while the prompt is open, then the user says yes."""

    async def confirm(cmd, verdict):
        for reason in reasons:
            holder["brain"].interrupt(reason)
        if stop:
            holder["brain"].killswitch.trigger("Stop")
        return True

    return confirm


def test_the_keys_that_answer_a_terminal_confirmation_are_not_a_takeover():
    holder = {}
    brain, gate, sink, ks = build(risk=4, confirm=answer_with(holder, "user key_down", "user key_down"))
    holder["brain"] = brain
    t = dispatch(brain, "click 10 10")
    assert sink.sent == [("click 10 10", False)]
    assert "skipped" not in t.extra and t.extra["verdict"] == "allow"
    assert not brain.interrupted.is_set() and not ks.stopped


@pytest.mark.parametrize(
    ("reasons", "stop"),
    [(("user key_down",), True), (("user key_down", "user mouse_down"), False), (("user scroll",), False)],
)
def test_the_kill_switch_or_a_mouse_takeover_during_the_prompt_still_skips(reasons, stop):
    holder = {}
    brain, gate, sink, ks = build(risk=4, confirm=answer_with(holder, *reasons, stop=stop))
    holder["brain"] = brain
    t = dispatch(brain, "click 10 10")
    assert sink.sent == [] and t.extra["skipped"] == "interrupted"
    assert ks.stopped if stop else brain.interrupted.is_set()


@pytest.mark.parametrize("clock", ["fine", "windows"])
@pytest.mark.parametrize("keycode", sorted(RETURN_KEYCODES))
def test_the_return_that_lands_just_after_the_prompt_closes_is_absorbed(keycode, clock, monkeypatch):
    if clock == "windows":
        as_windows_clock(monkeypatch)
    # The monitor's callback for the Return that answered can run after the
    # prompt returned: a moment later it is still the answer. Past the grace
    # (and with no prompt at all) it is a takeover again.
    # Each key carries the time it was pressed (`at`, as the CLI monitor
    # stamps it), so how long the run takes to get here does not matter.
    holder = {}
    brain, gate, sink, _ = build(risk=4, confirm=answer_with(holder))
    holder["brain"] = brain
    dispatch(brain, "click 10 10")
    brain.interrupt("user key_down", keycode, at=brain._answered_t + ANSWER_GRACE_S / 2)
    assert not brain.interrupted.is_set() and brain.takeovers == 0
    brain.interrupt("user key_down", keycode, at=brain._answered_t + 2 * ANSWER_GRACE_S)
    assert brain.interrupted.is_set() and brain.takeovers == 1
    fresh, *_ = build()
    fresh.interrupt("user key_down", keycode)
    assert fresh.interrupted.is_set() and fresh.takeovers == 1


@pytest.mark.parametrize("keycode", [None, 0, 16, 53])
def test_any_other_key_just_after_the_prompt_closes_is_a_takeover(keycode):
    # Only a late Return or Enter is the answer once the prompt has closed.
    holder = {}
    brain, gate, sink, _ = build(risk=4, confirm=answer_with(holder))
    holder["brain"] = brain
    dispatch(brain, "click 10 10")
    assert time.monotonic() - brain._answered_t < ANSWER_GRACE_S
    brain.interrupt("user key_down", keycode)
    assert brain.interrupted.is_set() and brain.takeovers == 1


@pytest.mark.parametrize("clock", ["fine", "windows"])
def test_a_key_is_judged_by_when_it_was_pressed_not_when_the_loop_handles_it(clock, monkeypatch):
    # The monitor stamps each key on its own thread (cli.watch_user_input);
    # the loop can handle it long after the prompt closed.
    if clock == "windows":
        as_windows_clock(monkeypatch)

    async def confirm(cmd, verdict):
        await asyncio.sleep(0.05)  # the user reads the prompt and types y, Return
        return True

    brain, gate, sink, _ = build(risk=4, confirm=confirm)
    before = time.monotonic() - 1.0
    dispatch(brain, "click 10 10")
    asked, answered = brain._asked_t, brain._answered_t
    assert before < asked < answered
    late = answered + 2 * ANSWER_GRACE_S  # the loop gets to the keys only now
    monkeypatch.setattr(time, "monotonic", lambda: late)
    brain.interrupt("user key_down", 16, at=asked)  # "y", typed while the prompt was open
    brain.interrupt("user key_down", min(RETURN_KEYCODES), at=answered + 0.02)  # its late Return
    assert not brain.interrupted.is_set() and brain.takeovers == 0
    brain.interrupt("user key_down", 16, at=before)  # pressed before the prompt opened
    assert brain.interrupted.is_set() and brain.takeovers == 1


@pytest.mark.parametrize("clock", ["fine", "windows"])
def test_a_key_pressed_before_the_prompt_opened_is_a_takeover_even_while_it_is_open(clock, monkeypatch):
    # The loop is busy and handles a key pressed before the confirmation
    # opened only once the prompt is up: it was not the answer.
    if clock == "windows":
        as_windows_clock(monkeypatch)
    holder = {}
    before = time.monotonic() - 1.0

    async def confirm(cmd, verdict):
        holder["brain"].interrupt("user key_down", 0, at=before)
        holder["brain"].interrupt("user key_down", 16)  # "y", pressed now: the answer
        return True

    brain, gate, sink, _ = build(risk=4, confirm=confirm)
    holder["brain"] = brain
    dispatch(brain, "click 10 10")
    assert brain.interrupted.is_set() and brain.takeovers == 1


def test_keys_while_the_prompt_is_open_are_the_answer_whatever_they_are():
    holder = {}
    keys = [("user key_down", 16), ("user key_down", 0), ("user key_down", 36)]

    async def confirm(cmd, verdict):
        for reason, keycode in keys:
            holder["brain"].interrupt(reason, keycode)
        return True

    brain, gate, sink, _ = build(risk=4, confirm=confirm)
    holder["brain"] = brain
    dispatch(brain, "click 10 10")
    assert sink.sent == [("click 10 10", False)]
    assert not brain.interrupted.is_set() and brain.takeovers == 0


def test_only_user_input_counts_as_a_takeover():
    brain, *_ = build()
    brain.interrupt("needs_replan")
    assert brain.interrupted.is_set() and brain.takeovers == 0
    brain.interrupt("user mouse_move")
    assert brain.takeovers == 1


def test_on_the_app_path_input_during_the_confirmation_still_skips():
    # The app answers in its own window; the CLI rule does not apply there.
    holder = {}
    brain, gate, sink, _ = build(risk=4, confirm=answer_with(holder, "user key_down"), app_client=True)
    holder["brain"] = brain
    t = dispatch(brain, "click 10 10")
    assert sink.sent == [] and t.extra["skipped"] == "interrupted"


@pytest.mark.parametrize("stop", [False, True])
def test_a_typed_yes_at_the_prompt_types_the_line_in_a_full_run(stop):
    # Ported from public #327 (Theskr142): the whole CLI loop, not one line.
    from test_brain import make

    brain, _, backend, _ = make(
        'type "sample"\n', decider=FakeDecider({"risk": 4}), dry_run=False, max_turns=1, app_response_timeout_s=0.01
    )

    async def confirm(cmd, verdict):
        brain.interrupt("user key_down")  # the terminal monitor sees the user's own answer
        if stop:
            brain.killswitch.trigger("stopped")
        return True

    brain.gate.live = True
    brain.gate.confirm = confirm
    result = asyncio.run(brain.run("fill the field"))
    if stop:
        assert result.status == "stopped" and not backend.posted
    else:
        assert [e.text for e in backend.posted] == ["sample"]


# ------------------------------------------------ what a skipped line leaves behind
def test_a_skipped_hold_or_release_leaves_the_gate_held_keys_as_they_were():
    brain, gate, sink, _ = build()
    gate.hook = lambda kw: stop_on(brain, "interrupt")
    t = dispatch(brain, "hold shift")
    assert t.extra["skipped"] == "interrupted" and "shift" not in gate.held
    brain.interrupted.clear()
    gate.hook = None
    dispatch(brain, "hold shift")
    assert "shift" in gate.held
    gate.hook = lambda kw: stop_on(brain, "interrupt")
    t = dispatch(brain, "release shift")
    assert t.extra["skipped"] == "interrupted" and "shift" in gate.held  # never let go


def test_a_skipped_line_does_not_count_toward_the_repeat_guard():
    brain, gate, sink, _ = build()
    dispatch(brain, "click 10 10")
    gate.hook = lambda kw: stop_on(brain, "interrupt")
    t = dispatch(brain, "click 20 20")
    assert t.extra["skipped"] == "interrupted"
    assert brain._turn_actions == ["click 10 10"]


# ------------------------------------------------ a skipped click and the no-change done check (#231)
def test_a_skipped_click_is_not_the_turns_click_for_the_no_change_done_check():
    # A click that changes nothing refuses a done in the same turn. A click a
    # stop skipped never reached the screen, so it is not that click.
    brain, gate, sink, _ = build()
    brain.cfg.dry_run, brain.cfg.app_response_timeout_s = False, 0.01  # the ring never changes
    gate.hook = lambda kw: stop_on(brain, "interrupt")
    t = dispatch(brain, "click 20 20")
    assert t.extra["skipped"] == "interrupted" and sink.sent == []
    brain.interrupted.clear()
    gate.hook = None
    dispatch(brain, 'done "x"')
    assert brain._done_summary == "x"
    assert brain._last_mutating_cmd is None and brain._last_dispatch_t is None  # `acted` is False
    assert asyncio.run(brain._settle()) is False
    assert not any("No visible screen change" in f for f in brain.feedback)


@pytest.mark.parametrize("clock", ["fine", "windows"])
def test_a_skipped_click_does_not_move_the_click_time(clock, monkeypatch):
    if clock == "windows":
        as_windows_clock(monkeypatch)
    brain, gate, sink, _ = build()
    first = dispatch(brain, "click 10 10")
    changes = brain._changes_at_mutation
    assert brain._last_dispatch_t == first.dispatched_t
    # On a 15.6 ms clock both clicks often read the same time, and then the
    # checks below could not tell them apart. The click that ran is put one
    # second in the past, so the skipped click's time differs from it on
    # any clock and moving the click time to it would show.
    first.dispatched_t = brain._last_dispatch_t = first.dispatched_t - 1.0
    gate.hook = lambda kw: stop_on(brain, "interrupt")
    skipped = dispatch(brain, "click 20 20")
    assert skipped.extra["skipped"] == "interrupted" and skipped.dispatched_t > first.dispatched_t
    assert brain._last_dispatch_t == first.dispatched_t  # the click that ran, not the skipped one
    assert brain._last_mutating_cmd.raw == "click 10 10" and brain._changes_at_mutation == changes


def test_a_run_whose_only_click_was_skipped_finishes_on_a_later_done():
    from test_brain import make

    brain, provider, backend, _ = make(
        ["click 746 519\n", 'done "opened"\n'],
        decider=FakeDecider({"risk": 4, "step_done": 0.9}),
        dry_run=False,
        max_turns=3,
        app_response_timeout_s=0.01,
        early_done_threshold=None,
    )

    async def confirm(cmd, verdict):
        if cmd.verb == "click":
            brain.interrupt("user mouse_down")  # a real takeover while the prompt is open
        return True

    brain.gate.live, brain.gate.confirm = True, confirm
    result = asyncio.run(brain.run("open the video"))
    assert not any(e.kind == "mouse_down" for e in backend.posted)
    assert result.status == "done" and len(provider.calls) == 2
    assert "No visible screen change" not in provider.calls[1]["messages"][1].content


# ------------------------------------------------ the server sink's last await
class LabelSession:
    """The parts of server.session.Session that WireSink.execute uses. The
    label update is the sink's last await before it posts the line."""

    def __init__(self, brain_ref, on_label=None):
        self.brain_ref = brain_ref
        self.on_label = on_label
        self.mode, self.local, self.cmd_id = "background", False, "c_000000000001"
        self.posted: list[dict] = []
        self.acted: list = []
        self.action_times: list = []

    def validate_mode(self, mode):
        pass

    def frame_hold(self, frame=None):
        return None

    async def label(self, value):
        if self.on_label is not None:
            self.on_label(self.brain_ref["brain"])

    async def request(self, key, kind, timeout, **data):
        self.posted.append(data)
        return {"ok": True}


@pytest.mark.parametrize("how", [None, "stop", "interrupt"])
def test_a_stop_while_the_label_goes_out_posts_nothing(how):
    from freefall.server.dispatch import WireSink

    holder = {}
    brain, gate, _, ks = build()
    holder["brain"] = brain
    s = LabelSession(holder, (lambda b: stop_on(b, how)) if how else None)
    s.clock, s.ring = brain.clock, brain.ring
    sink = WireSink(s)
    sink.stopping = brain._stopping
    brain.executor = sink
    t = dispatch(brain, "click 10 10")
    if how is None:
        assert [c["line"] for p in s.posted for c in p["cmds"]] == ["click 10 10"]
        assert "skipped" not in t.extra
    else:
        assert s.posted == [] and t.extra["skipped"] == "interrupted" and "error" not in t.extra
        assert brain._turn_actions == []


def test_the_session_brain_gives_its_sink_the_stop_check():
    from freefall.config import Config
    from freefall.server.session import Session

    b = Session(Config(provider="fake", decider="fake")).brain()
    assert b.executor.stopping == b._stopping
