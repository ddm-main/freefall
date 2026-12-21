"""Approved keyboard lines go to the target app, not the terminal (issue #236).

The CLI posts keys to whichever app has focus. To answer a terminal
confirmation the user brings the terminal forward, so the brain records the
app in front when the prompt opens and, before the next keyboard line, brings
it back and checks it is frontmost; if it cannot, the line is refused and
nothing is typed. The frontmost app is a fake here: no real app is activated,
no pointer moves and nothing is typed into a real app.
"""

import asyncio
import subprocess

import pytest

from freefall.act import focus
from freefall.act.focus import MacFrontApp, bring_to_front, make_front_app
from freefall.brain import loop
from freefall.brain.loop import TARGET_NOT_IN_FRONT, sends_keys
from freefall.commands import parse_line
from freefall.decide.fake import FakeDecider
from freefall.elements import parse_table

from brain_host import as_brain_host
from test_elements import FIELD, payload
from test_stop_before_send import build, dispatch

TARGET, TERMINAL, OTHER = 100, 200, 300
BUNDLES = {TARGET: "com.example.A", TERMINAL: "com.example.terminal", OTHER: "com.example.dialog"}


@pytest.fixture(autouse=True)
def macos_brain(monkeypatch):
    as_brain_host(monkeypatch, "macos")
    # _retarget reads the front app once after a click, without waiting.
    monkeypatch.setattr(loop, "RETARGET_WAIT_S", 0.0)


class FakeFront:
    """The frontmost app. `obeys`: activating an app puts it in front.
    `opens`: the `open -b` fallback puts it in front."""

    def __init__(self, front=TARGET, obeys=True, accepts=True, opens=False, bundles=None):
        self.front = front
        self.obeys = obeys
        self.accepts = accepts
        self.opens = opens
        self.bundles = dict(BUNDLES if bundles is None else bundles)
        self.reads = 0
        self.activated: list[int] = []
        self.opened: list[int] = []

    def front_pid(self):
        self.reads += 1
        return self.front

    def activate(self, pid):
        self.activated.append(pid)
        if self.obeys:
            self.front = pid
        return self.accepts

    def open_app(self, pid):
        self.opened.append(pid)
        if self.opens:
            self.front = pid
        return self.opens

    def bundle_id(self, pid):
        return self.bundles.get(pid)

    def app_name(self, pid):
        return None if self.bundles.get(pid) is None else f"App {pid}"


def no_wait(monkeypatch):
    monkeypatch.setattr(focus, "REFOCUS_POLL_S", 0.0)
    monkeypatch.setattr(focus.time, "sleep", lambda s: None)


def cli_brain(front, *, switch_to=TERMINAL, answer=True, risk=4, click_brings=None):
    """A CLI brain whose terminal prompt is answered after the user brought
    `switch_to` to the front. The sink records the frontmost app at each send;
    a click puts `click_brings` in front when set. `answer`: one answer for
    every prompt, or a list, one per prompt in order. Every prompt is kept in
    `sink.prompts` as (line, reason)."""
    answers = list(answer) if isinstance(answer, (list, tuple)) else None
    prompts: list[tuple[str, str]] = []

    async def confirm(cmd, verdict):
        prompts.append((cmd.raw, verdict.reason))
        if switch_to is not None:
            front.front = switch_to
        return answers.pop(0) if answers is not None else answer

    brain, gate, sink, ks = build(risk=risk, confirm=confirm)
    # The field the click lands on is a real search field (the Mac client
    # reports the AXSearchField subrole as its role): its Return searches and
    # does not ask by itself, so these tests see only the refocus prompts.
    brain.table = parse_table(payload(dict(FIELD, role="AXSearchField")))
    brain.front_app = front
    sent_front: list[int | None] = []
    execute = sink.execute

    async def recording(cmd, frame):
        sent_front.append(front.front)
        res = await execute(cmd, frame)
        if click_brings is not None and cmd.verb == "click":
            front.front = click_brings
        return res

    sink.execute = recording
    sink.prompts = prompts
    return brain, sink, ks, sent_front


@pytest.mark.parametrize("line", ['type "hello"', "press cmd+return", "press return"])
def test_a_keyboard_line_after_a_prompt_is_sent_only_once_the_target_is_in_front(line):
    front = FakeFront()
    brain, sink, ks, sent_front = cli_brain(front)
    t = dispatch(brain, line)
    assert front.activated == [TARGET]
    assert sink.sent == [(line, False)] and sent_front == [TARGET]
    assert "error" not in t.extra and not ks.stopped


def test_type_into_an_element_after_a_prompt_refocuses_first():
    # `type #N` sends keys like `type`; the CLI's own sink then rejects
    # element lines, but only once the target is back in front.
    front = FakeFront()
    brain, sink, ks, sent_front = cli_brain(front)
    dispatch(brain, 'type #1 "hello"')
    assert front.activated[:1] == [TARGET]
    assert sent_front and all(pid == TARGET for pid in sent_front)


def test_holding_a_key_after_a_prompt_refocuses_first():
    front = FakeFront()
    brain, sink, ks, sent_front = cli_brain(front, click_brings=TARGET)
    dispatch(brain, "click 10 10")
    front.front = TERMINAL  # the user goes back to the terminal
    dispatch(brain, "hold shift")
    assert front.activated == [TARGET] and sent_front == [TERMINAL, TARGET]


@pytest.mark.parametrize(("obeys", "accepts"), [(False, True), (False, False), (True, False)])
def test_a_target_that_does_not_come_back_refuses_the_line_and_types_nothing(monkeypatch, obeys, accepts):
    no_wait(monkeypatch)
    front = FakeFront(obeys=obeys, accepts=accepts)
    brain, sink, ks, sent_front = cli_brain(front)
    t = dispatch(brain, 'type "hello"')
    assert sink.sent == [] and sent_front == []
    assert t.extra["error"] == TARGET_NOT_IN_FRONT
    assert any("target app is not in front" in f for f in brain.feedback)
    # A refused line stops the CLI run (the lines after it assumed it ran).
    assert ks.stopped


def test_no_prompt_no_refocus():
    front = FakeFront(front=TERMINAL)
    brain, sink, ks, sent_front = cli_brain(front, risk=0)
    dispatch(brain, 'type "hello"')
    assert front.reads == 0 and front.activated == []
    assert sink.sent == [('type "hello"', False)]


def test_the_refocus_happens_once_per_prompt():
    front = FakeFront()
    brain, sink, ks, sent_front = cli_brain(front)
    dispatch(brain, 'type "one"')
    front.front = TERMINAL  # anything after the refocus is the planner's own doing
    brain.gate.decider = FakeDecider({"risk": 0})
    dispatch(brain, 'type "two"')
    assert front.activated == [TARGET]
    assert sent_front == [TARGET, TERMINAL]


def test_pointer_lines_are_not_refocused():
    front = FakeFront()
    brain, sink, ks, sent_front = cli_brain(front)
    dispatch(brain, "click 10 10")
    dispatch(brain, "scroll 10 10 0 3")
    assert front.activated == []
    assert [s for s, _ in sink.sent] == ["click 10 10", "scroll 10 10 0 3"]


def test_a_keyboard_line_after_an_approved_click_still_comes_back_from_the_terminal():
    front = FakeFront()
    brain, sink, ks, sent_front = cli_brain(front, click_brings=TARGET)
    dispatch(brain, "click 10 10")
    front.front = TERMINAL  # the user goes back to the terminal
    brain.gate.decider = FakeDecider({"risk": 0})
    dispatch(brain, 'type "hello"')
    assert front.activated == [TARGET] and sent_front[-1] == TARGET


def test_a_third_app_in_front_with_no_click_pending_refuses_without_asking():
    # No click is pending (the click brought the target forward in time),
    # and another app is in front that is neither the target nor the app
    # the user answered in (a dialog such as SecurityAgent came forward on
    # its own): nothing is activated and nothing is typed.
    front = FakeFront()
    brain, sink, ks, sent_front = cli_brain(front, click_brings=TARGET)
    dispatch(brain, "click 10 10")
    assert not brain._target_pending
    front.front = OTHER
    brain.gate.decider = FakeDecider({"risk": 0})
    t = dispatch(brain, 'type "hello"')
    assert front.activated == [] and [s for s, _ in sink.sent] == ["click 10 10"]
    assert t.extra["error"] == TARGET_NOT_IN_FRONT and ks.stopped
    assert len(sink.prompts) == 1  # the click's only


def test_a_third_app_in_front_that_was_not_recorded_refuses_the_line():
    # A click is pending (it left the terminal in front) and a dialog came
    # forward: it may not be what the click brought, so the user is asked;
    # no (the default) refuses the line and nothing is typed.
    front = FakeFront()
    brain, sink, ks, sent_front = cli_brain(front, answer=[True, False])
    dispatch(brain, "click 10 10")
    assert brain._target_pending
    front.front = OTHER
    brain.gate.decider = FakeDecider({"risk": 0})
    t = dispatch(brain, 'type "hello"')
    assert len(sink.prompts) == 2 and "com.example.dialog" in sink.prompts[1][1]
    assert front.activated == [] and [s for s, _ in sink.sent] == ["click 10 10"]
    assert t.extra["error"] == TARGET_NOT_IN_FRONT and ks.stopped


# ------------------------------------------------ a pending click: ask before adopting
def pending_click(front, answer):
    brain, sink, ks, sent_front = cli_brain(front, answer=answer)
    dispatch(brain, "click 10 10")  # leaves the terminal in front: pending
    assert brain._target_pending and front.front == TERMINAL
    brain.gate.decider = FakeDecider({"risk": 0})
    return brain, sink, ks, sent_front


@pytest.mark.parametrize("line", ['type "hello"', "press return"])
def test_p1_a_dialog_in_front_with_a_click_pending_asks_and_no_sends_nothing(line):
    # P1 (type) and P1b (press return, which would hit the dialog's default
    # button): the user is asked with the app's name, bundle id and the line.
    front = FakeFront()
    brain, sink, ks, sent_front = pending_click(front, [True, False])
    front.front = OTHER  # a dialog D came forward on its own
    t = dispatch(brain, line)
    assert len(sink.prompts) == 2
    asked_line, reason = sink.prompts[1]
    assert asked_line == line
    assert reason == 'the click brought "App 300" (com.example.dialog) forward; type into it?'
    assert [s for s, _ in sink.sent] == ["click 10 10"] and front.activated == []
    assert t.extra["error"] == TARGET_NOT_IN_FRONT and ks.stopped


@pytest.mark.parametrize(
    "bundle",
    [
        "com.apple.SecurityAgent",
        "com.apple.CoreServicesUIAgent",
        "com.apple.coreservices.uiagent",
        "com.apple.UserNotificationCenter",
        "com.apple.LocalAuthentication.UIAgent",
        None,  # unreadable
    ],
)
@pytest.mark.parametrize("line", ['type "hello"', "press return"])
def test_system_agents_and_unreadable_bundles_are_refused_without_asking(bundle, line):
    front = FakeFront(bundles={**BUNDLES, OTHER: bundle})
    brain, sink, ks, sent_front = pending_click(front, True)
    front.front = OTHER
    t = dispatch(brain, line)
    assert len(sink.prompts) == 1  # the click's only: no ask
    assert [s for s, _ in sink.sent] == ["click 10 10"] and front.activated == []
    assert t.extra["error"] == TARGET_NOT_IN_FRONT and ks.stopped


def test_yes_types_into_the_adopted_app_through_the_normal_prompt_path():
    # Yes: the ask is a normal prompt. It records the app in front as the
    # target and the terminal as the app answered in; the app is brought
    # back, read again right before the send, and typed into.
    front = FakeFront()
    brain, sink, ks, sent_front = pending_click(front, [True, True])
    front.front = OTHER
    t = dispatch(brain, 'type "hello"')
    assert len(sink.prompts) == 2
    assert "error" not in t.extra and not ks.stopped
    assert brain._refocus_target == OTHER and brain._answered_in == TERMINAL and not brain._target_pending
    assert front.activated == [OTHER] and sent_front[-1] == OTHER


def test_yes_is_refused_when_the_app_in_front_changed_before_the_ask():
    # The candidate app was in front for the line's read, but the terminal
    # was in front when the ask opened: the ask recorded nothing new, the
    # click is still pending, and the line is refused even on a yes.
    class Script(FakeFront):
        script: list = []

        def front_pid(self):
            self.reads += 1
            if self.script:
                self.front = self.script.pop(0)
            return self.front

    front = Script()
    brain, sink, ks, sent_front = pending_click(front, [True, True])
    front.script = [OTHER, TERMINAL]  # the line's read, then the ask opening
    t = dispatch(brain, 'type "hello"')
    assert len(sink.prompts) == 2
    assert not brain._target_pending and brain._refocus_target is None  # dropped, not left pending
    assert [s for s, _ in sink.sent] == ["click 10 10"] and front.activated == []
    assert t.extra["error"] == TARGET_NOT_IN_FRONT


# ------------------------------------------------ an ask that ends without a clean yes
class ScriptFront(FakeFront):
    """`script`: the next reads, in order; then the last front app stays."""

    script: list = []

    def front_pid(self):
        self.reads += 1
        if self.script:
            self.front = self.script.pop(0)
        return self.front


def ask_with_mouse(front, outcome):
    """A click is pending, a dialog D is in front, a type line asks to adopt
    it. While the ask is open the user clicks the terminal (mouse input, a
    takeover), then answers `outcome`: "no", "timeout" (no answer: False),
    "raise" (Ctrl+C or EOF surfacing as an exception) or "yes"."""
    brain, sink, ks, sent_front = pending_click(front, True)
    front.front = OTHER

    async def confirm(cmd, verdict):
        sink.prompts.append((cmd.raw, verdict.reason))
        front.front = TERMINAL
        brain.interrupt("user mouse_down")
        if outcome == "timeout":
            await asyncio.sleep(0)
        if outcome == "raise":
            raise EOFError
        return outcome == "yes"

    brain.gate.confirm = confirm
    return brain, sink, ks, sent_front


def next_turn_types(brain, front):
    """The run goes on after the idle wait: a keyboard line, no prompt."""
    brain.interrupted.clear()
    front.front = TERMINAL
    return dispatch(brain, 'type "hello"')


@pytest.mark.parametrize("outcome", ["no", "timeout"])
def test_a_declined_ask_with_mouse_input_never_types_into_the_dialog_later(outcome):
    front = FakeFront()
    brain, sink, ks, sent_front = ask_with_mouse(front, outcome)
    t = dispatch(brain, 'type "hello"')
    assert t.extra.get("skipped") == "interrupted" or t.extra.get("error") == TARGET_NOT_IN_FRONT
    assert brain._refocus_target is None and not brain._target_pending
    t = next_turn_types(brain, front)
    assert front.activated == [] and [s for s, _ in sink.sent] == ["click 10 10"]
    assert t.extra["error"] == TARGET_NOT_IN_FRONT


def test_an_ask_that_raises_drops_the_target():
    front = FakeFront()
    brain, sink, ks, sent_front = ask_with_mouse(front, "raise")
    with pytest.raises(EOFError):
        dispatch(brain, 'type "hello"')
    assert brain._refocus_target is None and not brain._target_pending
    t = next_turn_types(brain, front)
    assert front.activated == [] and [s for s, _ in sink.sent] == ["click 10 10"]
    assert t.extra["error"] == TARGET_NOT_IN_FRONT


def test_adopt_changed_with_mouse_input_never_types_into_the_app_the_ask_recorded():
    # The line read D, but another app X was in front when the ask opened,
    # so the ask recorded X. The user says yes (to D) with mouse input: the
    # line is skipped, and X, which the user never approved, is dropped.
    front = ScriptFront()
    brain, sink, ks, sent_front = ask_with_mouse(front, "yes")
    front.script = [OTHER, 400]  # the line's read, then the ask opening
    dispatch(brain, 'type "hello"')
    assert brain._refocus_target is None and not brain._target_pending
    t = next_turn_types(brain, front)
    assert front.activated == [] and [s for s, _ in sink.sent] == ["click 10 10"]
    assert t.extra["error"] == TARGET_NOT_IN_FRONT


def test_a_yes_with_mouse_input_keeps_the_adopted_app():
    # Only an explicit yes for the app asked about keeps it as the target:
    # the line is skipped (mouse input), the next turn's line goes to it.
    front = FakeFront()
    brain, sink, ks, sent_front = ask_with_mouse(front, "yes")
    t = dispatch(brain, 'type "hello"')
    assert t.extra.get("skipped") == "interrupted"
    assert brain._refocus_target == OTHER
    t = next_turn_types(brain, front)
    assert "error" not in t.extra and front.activated == [OTHER] and sent_front[-1] == OTHER


def test_a_takeover_clears_a_pending_click_and_nothing_is_adopted():
    front = FakeFront()
    brain, sink, ks, sent_front = pending_click(front, True)
    brain.interrupt("user mouse_move")
    assert not brain._target_pending and brain._refocus_target is None
    brain.interrupted.clear()  # the run goes on after the user is idle again
    front.front = OTHER
    t = dispatch(brain, 'type "hello"')
    assert len(sink.prompts) == 1 and front.activated == []
    assert [s for s, _ in sink.sent] == ["click 10 10"] and t.extra["error"] == TARGET_NOT_IN_FRONT


def test_a_second_click_that_leaves_the_terminal_in_front_rearms_pending():
    events = []
    front = FakeFront()
    brain, sink, ks, sent_front = pending_click(front, True)
    brain.telemetry = type("T", (), {"event": lambda self, t, **kw: events.append(kw)})()
    dispatch(brain, "click 20 20")
    assert brain._target_pending
    assert [e["result"] for e in events if "result" in e][-1] == "pending_rearmed"


# ------------------------------------------------ the app the user answered in unread
class FailsAfterAnswer(FakeFront):
    """The read right after the prompt is answered fails (lsappinfo)."""

    fail_next = False

    def front_pid(self):
        if self.fail_next:
            self.fail_next = False
            self.reads += 1
            return None
        return super().front_pid()


@pytest.mark.parametrize(("at_prompt", "label"), [(TERMINAL, "terminal in front"), (TARGET, "app A in front")])
def test_an_unread_answered_in_app_refuses_the_line(at_prompt, label):
    front = FailsAfterAnswer(front=at_prompt)

    async def confirm(cmd, verdict):
        front.front = TERMINAL
        front.fail_next = True
        return True

    brain, gate, sink, ks = build(risk=4, confirm=confirm)
    brain.front_app = front
    t = dispatch(brain, 'type "hello"')
    assert brain._answered_in is None
    assert sink.sent == [] and front.activated == [] and front.opened == []
    assert t.extra["error"] == TARGET_NOT_IN_FRONT and ks.stopped


def test_an_unread_answered_in_app_skips_the_retarget():
    front = FailsAfterAnswer()

    async def confirm(cmd, verdict):
        front.front = TERMINAL
        front.fail_next = True
        return True

    brain, gate, sink, ks = build(risk=4, confirm=confirm)
    brain.front_app = front
    dispatch(brain, "click 10 10")
    reads = front.reads
    front.front = OTHER
    brain.gate.decider = FakeDecider({"risk": 0})
    t = dispatch(brain, 'type "hello"')
    assert brain._refocus_target == TARGET  # the click recorded nothing
    assert front.reads == reads  # refused before any read
    assert [s for s, _ in sink.sent] == ["click 10 10"] and t.extra["error"] == TARGET_NOT_IN_FRONT


# ------------------------------------------------ an app that comes forward late
def late_click(monkeypatch, delay):
    """A CLI brain on a fake clock with the real 0.5 s retarget wait: the
    approved click leaves the terminal in front, and B (OTHER) comes forward
    `delay` seconds after it. Returns (brain, sink, ks, sent_front, front,
    clock) right after the click and its retarget wait."""
    assert loop.RETARGET_WAIT_S == 0.0  # the autouse fixture; the real value below
    monkeypatch.setattr(loop, "RETARGET_WAIT_S", 0.5)
    clock = {"now": 0.0}
    monkeypatch.setattr(loop.time, "sleep", lambda s: clock.__setitem__("now", clock["now"] + s))

    class Late(FakeFront):
        late_at = None

        def front_pid(self):
            if self.late_at is not None and clock["now"] >= self.late_at:
                self.front, self.late_at = OTHER, None
            return super().front_pid()

    front = Late()
    brain, sink, ks, sent_front = cli_brain(front)

    async def execute(cmd, frame, _ex=sink.execute):
        res = await _ex(cmd, frame)
        if cmd.verb == "click":
            front.late_at = clock["now"] + delay
        return res

    sink.execute = execute
    dispatch(brain, "click 10 10")
    assert 0.4 <= clock["now"] < delay  # the retarget waited the full window and saw only the terminal
    assert front.front == TERMINAL
    brain.gate.decider = FakeDecider({"risk": 0})
    return brain, sink, ks, sent_front, front, clock


def test_s3a_the_terminal_still_in_front_after_a_click_refuses_the_line(monkeypatch):
    # Probe S3a: the click left the terminal in front, B comes forward 0.7 s
    # after it, and the type line runs before that (at about 0.46 s): refused,
    # nothing typed into A (the app recorded at the prompt) or the terminal.
    brain, sink, ks, sent_front, front, clock = late_click(monkeypatch, 0.7)
    t = dispatch(brain, 'type "hello"')
    assert front.front == TERMINAL and clock["now"] < 0.7
    assert front.activated == [] and front.opened == []
    assert [s for s, _ in sink.sent] == ["click 10 10"] and sent_front == [TERMINAL]
    assert t.extra["error"] == TARGET_NOT_IN_FRONT and ks.stopped


def test_the_app_a_click_brings_after_the_wait_is_adopted(monkeypatch):
    # The terminal stayed in front through the wait, then B came forward
    # before the type line: B is the app the click brought, typed into B.
    brain, sink, ks, sent_front, front, clock = late_click(monkeypatch, 0.7)
    clock["now"] += 0.3
    t = dispatch(brain, 'type "hello"')
    assert "error" not in t.extra and not ks.stopped
    assert len(sink.prompts) == 2  # asked before adopting
    assert front.activated == [OTHER] and sent_front[-1] == OTHER
    assert brain._refocus_target == OTHER


def test_a_pending_target_with_the_old_target_in_front_refuses_the_line(monkeypatch):
    # The click left the terminal in front, then A (the app recorded at the
    # prompt) came forward, not a new app: the click brought nothing that can
    # be confirmed, so the line is refused.
    brain, sink, ks, sent_front, front, clock = late_click(monkeypatch, 0.7)
    front.late_at = None
    front.front = TARGET
    t = dispatch(brain, 'type "hello"')
    assert front.activated == [] and [s for s, _ in sink.sent] == ["click 10 10"]
    assert t.extra["error"] == TARGET_NOT_IN_FRONT and ks.stopped


def test_a_click_that_launches_a_slow_app_types_into_it_once_it_is_in_front(monkeypatch):
    # The click launches an app that takes 1.2 s to come forward; the type
    # line runs once it is in front: typed into the new app, not refused.
    brain, sink, ks, sent_front, front, clock = late_click(monkeypatch, 1.2)
    clock["now"] += 1.0
    t = dispatch(brain, 'type "hello"')
    assert "error" not in t.extra and front.activated == [OTHER] and len(sink.prompts) == 2
    assert [s for s, _ in sink.sent] == ["click 10 10", 'type "hello"'] and sent_front[-1] == OTHER


def test_an_app_that_comes_forward_during_activation_refuses_the_line(monkeypatch):
    # The target reads back in front, then B comes forward before the send:
    # the read right before the send refuses the line.
    no_wait(monkeypatch)

    class Steals(FakeFront):
        script: list = []

        def activate(self, pid):
            self.activated.append(pid)
            self.script = [TARGET, OTHER]  # read-back sees the target, the next read sees B
            return True

        def front_pid(self):
            self.reads += 1
            if self.script:
                self.front = self.script.pop(0)
            return self.front

    front = Steals()
    brain, sink, ks, sent_front = cli_brain(front)
    t = dispatch(brain, 'type "hello"')
    assert front.activated == [TARGET] and front.front == OTHER
    assert sink.sent == [] and sent_front == []
    assert t.extra["error"] == TARGET_NOT_IN_FRONT and ks.stopped


def test_the_target_is_read_again_right_before_the_send():
    front = FakeFront()
    brain, sink, ks, sent_front = cli_brain(front)
    dispatch(brain, 'type "hello"')
    # prompt open, prompt answered, the line's front read, bring_to_front's
    # first read, its read-back after activating, the read right before the send.
    assert front.reads == 6 and sent_front == [TARGET]


def test_no_target_refuses_the_line():
    # The frontmost app could not be read when the prompt opened (lsappinfo
    # failed): the line is refused, not typed into whatever is in front.
    front = FakeFront(front=None)
    brain, sink, ks, sent_front = cli_brain(front)
    t = dispatch(brain, 'type "hello"')
    assert sink.sent == [] and front.activated == []
    assert t.extra["error"] == TARGET_NOT_IN_FRONT and ks.stopped


def test_a_target_that_is_the_terminal_refuses_the_line():
    # The terminal was in front when the prompt opened (the run's start): the
    # recorded target is the app the user answered in. Typing "back" there is
    # what #236 guards against, so the line is refused.
    front = FakeFront(front=TERMINAL)
    brain, sink, ks, sent_front = cli_brain(front)
    t = dispatch(brain, 'type "hello"')
    assert sink.sent == [] and front.activated == []
    assert t.extra["error"] == TARGET_NOT_IN_FRONT and ks.stopped


def test_each_prompt_records_the_app_in_front_again():
    # Prompt 1 (a click) records the target; the click's app comes forward
    # only later; prompt 2 (a type line) opens with it in front: the text
    # goes there, not into the app recorded at prompt 1.
    front = FakeFront()
    brain, sink, ks, sent_front = cli_brain(front)
    dispatch(brain, "click 10 10")
    front.front = OTHER
    dispatch(brain, 'type "hello"')
    assert front.activated == [OTHER] and sent_front[-1] == OTHER


def test_prompt_click_prompt_type_types_into_the_app_the_click_brought_forward():
    front = FakeFront()
    brain, sink, ks, sent_front = cli_brain(front, click_brings=OTHER)
    dispatch(brain, "click 10 10")
    dispatch(brain, 'type "hello"')
    assert front.activated == [OTHER] and sent_front[-1] == OTHER


def test_the_user_back_in_the_terminal_after_a_click_types_into_the_app_the_click_brought():
    # Prompt (a click) records the target; the click brings another app
    # forward; the user clicks back into the terminal; a type line with no
    # prompt of its own goes to the app the click brought, not the first one.
    front = FakeFront()
    brain, sink, ks, sent_front = cli_brain(front, click_brings=OTHER)
    dispatch(brain, "click 10 10")
    front.front = TERMINAL
    brain.gate.decider = FakeDecider({"risk": 0})
    dispatch(brain, 'type "hello"')
    assert front.activated == [OTHER] and sent_front[-1] == OTHER


def test_retarget_waits_for_the_app_a_click_brings_forward(monkeypatch):
    monkeypatch.setattr(loop, "RETARGET_WAIT_S", 0.5)
    monkeypatch.setattr(loop.time, "sleep", lambda s: None)

    class Late(FakeFront):
        def front_pid(self):
            self.reads += 1
            if self.late is not None:
                self.late -= 1
                if self.late == 0:
                    self.front, self.late = OTHER, None
            return self.front

    front = Late()
    front.late = None
    brain, sink, ks, sent_front = cli_brain(front)

    async def execute(cmd, frame, _ex=sink.execute):
        res = await _ex(cmd, frame)
        front.late = 3  # the clicked app reads back in front on the 3rd read
        return res

    sink.execute = execute
    dispatch(brain, "click 10 10")
    front.front = TERMINAL
    brain.gate.decider = FakeDecider({"risk": 0})
    dispatch(brain, 'type "hello"')
    assert front.activated == [OTHER]


def test_an_unreadable_front_app_after_a_click_refuses_the_next_keyboard_line():
    front = FakeFront(front=TARGET)
    brain, sink, ks, sent_front = cli_brain(front, click_brings=None)

    async def execute(cmd, frame, _ex=sink.execute):
        res = await _ex(cmd, frame)
        front.front = None  # lsappinfo fails from here
        return res

    sink.execute = execute
    dispatch(brain, "click 10 10")
    front.front = TERMINAL
    brain.gate.decider = FakeDecider({"risk": 0})
    t = dispatch(brain, 'type "hello"')
    assert t.extra["error"] == TARGET_NOT_IN_FRONT and front.activated == []


def test_a_second_prompt_with_the_terminal_in_front_keeps_the_first_target():
    front = FakeFront()
    brain, sink, ks, sent_front = cli_brain(front, click_brings=TARGET)
    dispatch(brain, "click 10 10")  # first prompt: target in front, user answers in the terminal
    front.front = TERMINAL  # the user goes back to the terminal
    dispatch(brain, 'type "hello"')  # second prompt opens with the terminal in front
    assert front.activated == [TARGET] and sent_front[-1] == TARGET


def test_a_mouse_takeover_during_the_prompt_still_skips_without_refocusing():
    # #168: mouse input during the prompt skips the line. No app is activated.
    front = FakeFront()
    brain, sink, ks, sent_front = cli_brain(front)

    async def confirm(cmd, verdict):
        front.front = TERMINAL
        brain.interrupt("user mouse_move")
        return True

    brain.gate.confirm = confirm
    t = dispatch(brain, 'type "hello"')
    assert sink.sent == [] and t.extra["skipped"] == "interrupted"
    assert front.activated == []


def test_a_denied_line_sends_nothing_and_activates_nothing():
    front = FakeFront()
    brain, sink, ks, sent_front = cli_brain(front, answer=False)
    t = dispatch(brain, 'type "hello"')
    assert sink.sent == [] and t.extra["verdict"] == "deny" and front.activated == []


def test_the_app_path_never_refocuses():
    front = FakeFront()

    async def confirm(cmd, verdict):
        front.front = TERMINAL
        return True

    brain, gate, sink, ks = build(risk=4, confirm=confirm, app_client=True)
    brain.front_app = front
    dispatch(brain, 'type "hello"')
    assert front.reads == 0 and front.activated == []


@pytest.mark.parametrize("ok", [True, False])
def test_a_full_cli_run_types_into_the_target_or_nothing(monkeypatch, ok):
    from test_brain import make

    no_wait(monkeypatch)
    brain, _, backend, _ = make(
        'type "sample"\n', decider=FakeDecider({"risk": 4}), dry_run=False, max_turns=1, app_response_timeout_s=0.01
    )
    front = FakeFront(obeys=ok)

    async def confirm(cmd, verdict):
        brain.interrupt("user key_down")  # the user's own answer at the terminal
        front.front = TERMINAL
        return True

    brain.gate.live = True
    brain.gate.confirm = confirm
    brain.front_app = front
    result = asyncio.run(brain.run("fill the field"))
    if ok:
        assert [e.text for e in backend.posted] == ["sample"]
    else:
        assert result.status == "stopped" and not backend.posted


# ------------------------------------------------ which lines send keys
@pytest.mark.parametrize(
    ("line", "keys"),
    [
        ('type "a"', True),
        ("press cmd+a", True),
        ("press shift", True),
        ("hold shift", True),
        ("hold mouse", False),
        ("release shift", False),
        ("release all", False),
        ("click 1 1", False),
        ("move 1 1", False),
        ("scroll 10 10 0 3", False),
        ('say "hi"', False),
    ],
)
def test_sends_keys(line, keys):
    assert sends_keys(parse_line(line)) is keys


# ------------------------------------------------ act/focus.py
def test_bring_to_front_does_nothing_when_the_target_is_in_front():
    front = FakeFront(front=TARGET)
    assert bring_to_front(front, TARGET, sleep=lambda s: None)
    assert front.activated == []


def test_bring_to_front_waits_for_the_target_to_be_read_back():
    class Slow(FakeFront):
        def activate(self, pid):
            self.activated.append(pid)
            self.pending = 3
            return True

        def front_pid(self):
            if self.activated and self.pending == 0:
                self.front = TARGET
            elif self.activated:
                self.pending -= 1
            return self.front

    front = Slow(front=TERMINAL)
    assert bring_to_front(front, TARGET, timeout_s=1.0, poll_s=0.05, sleep=lambda s: None)


def test_bring_to_front_gives_up_after_the_timeout():
    sleeps = []
    front = FakeFront(front=TERMINAL, obeys=False)
    assert not bring_to_front(front, TARGET, timeout_s=0.2, poll_s=0.05, sleep=sleeps.append)
    assert len(sleeps) == 4 and front.front == TERMINAL


def test_mac_front_pid_reads_lsappinfo(monkeypatch):
    calls = []

    def run(args, **kw):
        calls.append(args)
        out = "ASN:0x0-0x1d1d1d:\n" if args[1] == "front" else '"pid"=4242\n'
        return subprocess.CompletedProcess(args, 0, stdout=out, stderr="")

    monkeypatch.setattr(focus.subprocess, "run", run)
    assert MacFrontApp().front_pid() == 4242
    assert calls == [[focus.LSAPPINFO, "front"], [focus.LSAPPINFO, "info", "-only", "pid", "ASN:0x0-0x1d1d1d:"]]


@pytest.mark.parametrize("out", ["", "garbage"])
def test_mac_front_pid_is_none_when_unreadable(monkeypatch, out):
    monkeypatch.setattr(
        focus.subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 0, stdout=out, stderr="")
    )
    assert MacFrontApp().front_pid() is None


def test_mac_front_pid_is_none_when_lsappinfo_fails(monkeypatch):
    def run(args, **kw):
        raise FileNotFoundError(args[0])

    monkeypatch.setattr(focus.subprocess, "run", run)
    assert MacFrontApp().front_pid() is None


def test_only_macos_has_a_front_app_reader(monkeypatch):
    monkeypatch.setattr(focus.sys, "platform", "win32")
    assert make_front_app() is None
    monkeypatch.setattr(focus.sys, "platform", "darwin")
    assert isinstance(make_front_app(), MacFrontApp)


# ------------------------------------------------ activation fallback
def test_bring_to_front_says_activation_brought_it():
    front = FakeFront(front=TERMINAL)
    assert bring_to_front(front, TARGET, sleep=lambda s: None) == "activate"
    assert front.opened == []


@pytest.mark.parametrize(("obeys", "accepts"), [(False, True), (True, False), (False, False)])
def test_bring_to_front_falls_back_to_open_by_bundle_id(obeys, accepts):
    front = FakeFront(front=TERMINAL, obeys=obeys, accepts=accepts, opens=True)
    assert bring_to_front(front, TARGET, timeout_s=0.1, poll_s=0.05, sleep=lambda s: None) == "open"
    assert front.activated == [TARGET] and front.opened == [TARGET]


def test_bring_to_front_fails_closed_when_the_fallback_does_not_bring_it_either():
    class OpensWrongInstance(FakeFront):
        def open_app(self, pid):
            self.opened.append(pid)
            self.front = OTHER  # another app with the same bundle id came forward
            return True

    front = OpensWrongInstance(front=TERMINAL, obeys=False)
    assert bring_to_front(front, TARGET, timeout_s=0.1, poll_s=0.05, sleep=lambda s: None) is None


def test_a_line_typed_after_the_fallback_brought_the_target_back(monkeypatch):
    no_wait(monkeypatch)
    front = FakeFront(obeys=False, opens=True)
    brain, sink, ks, sent_front = cli_brain(front)
    dispatch(brain, 'type "hello"')
    assert front.opened == [TARGET] and sent_front == [TARGET]


def fake_mac(monkeypatch, bundle_out, open_rc=0):
    calls = []

    def run(args, **kw):
        calls.append(args)
        if args[0] == focus.OPEN:
            return subprocess.CompletedProcess(args, open_rc, stdout="", stderr="")
        return subprocess.CompletedProcess(args, 0, stdout=bundle_out, stderr="")

    monkeypatch.setattr(focus.subprocess, "run", run)
    return calls


def test_mac_open_app_opens_the_bundle_id_with_a_fixed_argv(monkeypatch):
    calls = fake_mac(monkeypatch, '"CFBundleIdentifier"="com.example.FixtureApp"\n')
    assert MacFrontApp().open_app(4242)
    assert calls == [
        [focus.LSAPPINFO, "info", "-only", "bundleid", "#4242"],
        ["/usr/bin/open", "-b", "com.example.FixtureApp"],
    ]


@pytest.mark.parametrize(
    "out",
    ["", '"CFBundleIdentifier"=[ NULL ] \n', '"CFBundleIdentifier"="-a Terminal"\n', '"CFBundleIdentifier"="a b"\n'],
)
def test_mac_open_app_opens_nothing_without_a_plain_bundle_id(monkeypatch, out):
    calls = fake_mac(monkeypatch, out)
    assert not MacFrontApp().open_app(4242)
    assert all(c[0] != focus.OPEN for c in calls)


def test_mac_open_app_reports_a_failed_open(monkeypatch):
    fake_mac(monkeypatch, '"CFBundleIdentifier"="com.example.FixtureApp"\n', open_rc=1)
    assert not MacFrontApp().open_app(4242)


def test_mac_open_app_survives_open_failing_to_run(monkeypatch):
    def run(args, **kw):
        if args[0] == focus.OPEN:
            raise subprocess.TimeoutExpired(args, 5)
        return subprocess.CompletedProcess(args, 0, stdout='"CFBundleIdentifier"="com.example.X"\n', stderr="")

    monkeypatch.setattr(focus.subprocess, "run", run)
    assert not MacFrontApp().open_app(4242)


@pytest.mark.parametrize(
    ("out", "name"),
    [
        ('"LSDisplayName"="Software Update"\n', "Software Update"),
        ('"LSDisplayName"="Evil\x1b[2Japp"\n', "Evil[2Japp"),
        ('"LSDisplayName"="' + "x" * 100 + '"\n', "x" * 60),
        ("", None),
        ('"LSDisplayName"=[ NULL ] \n', None),
    ],
)
def test_mac_app_name_reads_a_printable_display_name(monkeypatch, out, name):
    calls = fake_mac(monkeypatch, out)
    assert MacFrontApp().app_name(4242) == name
    assert calls == [[focus.LSAPPINFO, "info", "-only", "name", "#4242"]]
