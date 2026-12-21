"""The CLI planner stops when an action fails or the user declines it.

Ports public #296 (Theskr142). A declined or failed line inside `point`
already stops the run (#92); this covers every mutating line. The app's
brain (SessionBrain) stops or recovers on each line itself and is
unchanged.
"""

import asyncio
import sys
import threading
import time

import pytest

from freefall.act import windows
from freefall.brain import loop
from freefall.brain.loop import RETURN_KEYCODES
from freefall.commands import parse_line
from freefall.decide.fake import FakeDecider

from coarse_clock import as_windows_clock
from test_brain import make


def run_with_the_cli_monitor(brain, task, setup=None):
    """brain.run with the CLI's input monitor wiring (cli.watch_user_input):
    monitor events reach brain.interrupt on the loop, and a type line stops
    only on a takeover the brain did not ignore. Fake input only."""
    from freefall.act.interrupt import UserInputMonitor
    from freefall.cli import watch_user_input

    monitor = UserInputMonitor(brain.killswitch)

    async def go():
        monitor.on_user_input = watch_user_input(brain, brain.executor, asyncio.get_running_loop())
        if setup:
            setup(monitor)
        return await brain.run(task)

    return asyncio.run(go()), monitor


def test_user_takeover_during_typing_stops_the_line_and_queued_enter():
    script = 'type "' + "x" * 45 + '"\npress return\ndone "filled"\n'
    brain, provider, backend, _ = make(script, dry_run=False, app_response_timeout_s=0.01)
    provider.chunk = len(script)
    brain.executor.live = True
    output = []
    brain.print = output.append
    post = backend.post
    holder = {}

    def take_over(event):
        post(event)
        if event.kind == "unicode":
            holder["monitor"].handle("mouse_down", None, tagged=False)

    backend.post = take_over
    result, _ = run_with_the_cli_monitor(brain, "fill the form", lambda m: holder.update(monitor=m))
    assert result.status == "stopped" and "typing interrupted" in result.summary
    assert [(e.kind, e.text) for e in backend.posted] == [("unicode", "x" * 20)]
    assert [line for line in output if line.startswith("  posted:")] == [f"  posted: {backend.posted[0].describe()}"]


def test_esc_twice_during_typing_still_stops_the_run_with_its_own_reason():
    from freefall.act.interrupt import ESC_KEYCODE

    script = 'type "' + "x" * 45 + '"\npress return\ndone "filled"\n'
    brain, provider, backend, _ = make(script, dry_run=False, app_response_timeout_s=0.01)
    provider.chunk = len(script)
    brain.executor.live = True
    post = backend.post
    holder = {}

    def esc_twice(event):
        post(event)
        if event.kind == "unicode":
            holder["monitor"].handle("key_down", ESC_KEYCODE, tagged=False, now=10.0)
            holder["monitor"].handle("key_down", ESC_KEYCODE, tagged=False, now=10.3)

    backend.post = esc_twice
    result, _ = run_with_the_cli_monitor(brain, "fill the form", lambda m: holder.update(monitor=m))
    assert result.status == "stopped" and result.summary == "Esc pressed twice"
    assert [(e.kind, e.text) for e in backend.posted] == [("unicode", "x" * 20)]


def approved_type_line_with_a_key_after_the_prompt(keycode, delay_s, pace_s=0.03):
    """
    Return). The monitor's callback for one more key runs delay_s after the
    prompt returned, on the tap thread as on a real Mac, while the backend
    types 20 characters per chunk, pace_s apart (the event loop is blocked
    while it posts one). Fake input only."""
    script = 'type "' + "x" * 45 + '"\n'
    brain, provider, backend, _ = make(
        script, decider=FakeDecider({"risk": 4}), dry_run=False, max_turns=1, app_response_timeout_s=0.01
    )
    brain.executor.live = True
    brain.gate.live = True
    timers = []
    holder = {}

    async def confirm(cmd, verdict):
        # terminal_confirm waits on input() in a thread: the loop handles the
        # "y" while the prompt is still open.
        holder["monitor"].handle("key_down", 16, tagged=False)
        await asyncio.sleep(0.005)
        # The key is pressed delay_s from now. The timer thread may run late on
        # a slow machine, so the event carries its intended press time, as the
        # monitor stamps a real key when the OS delivers it.
        pressed = time.monotonic() + delay_s
        timer = threading.Timer(delay_s, holder["monitor"].handle, ("key_down", keycode, False, pressed))
        timers.append(timer)
        timer.start()
        return True

    brain.gate.confirm = confirm
    post = backend.post

    def paced(event):
        post(event)
        if event.kind == "unicode":
            time.sleep(pace_s)

    backend.post = paced
    try:
        result, _ = run_with_the_cli_monitor(brain, "fill the field", lambda m: holder.update(monitor=m))
    finally:
        for timer in timers:
            timer.join()
    return brain, backend, result


# The Return keys the input monitor reports on each OS: Return and keypad
# Enter (kVK_Return, kVK_ANSI_KeypadEnter) on a Mac, VK_RETURN (both Enter
# keys) on Windows, which brain/loop.py's RETURN_KEYCODES picks by host.
RETURN_KEYS = {"macos": [36, 76], "windows": [windows.VK_NAMES["return"]]}


def test_the_brain_reads_the_return_keys_of_its_own_os():
    assert RETURN_KEYCODES == frozenset(RETURN_KEYS["windows" if sys.platform == "win32" else "macos"])


@pytest.mark.parametrize("clock", ["fine", "windows"])
@pytest.mark.parametrize("delay_s", [0.01, 0.02, 0.03])
@pytest.mark.parametrize(("host", "keycode"), [(h, k) for h, keys in RETURN_KEYS.items() for k in keys])
def test_a_late_return_after_the_prompt_does_not_cut_the_approved_line(host, keycode, delay_s, clock, monkeypatch):
    # The reviewer's probe: with the raw monitor count this typed 20 or 40
    # of 45 characters and stopped with "typing interrupted by user input".
    # The brain reads the late key as `host` does, so a Windows Return is
    # checked on every runner; "windows" also ticks the clock in 15.6 ms
    # steps, as on the Windows runner.
    monkeypatch.setattr(loop, "RETURN_KEYCODES", frozenset(RETURN_KEYS[host]))
    if clock == "windows":
        as_windows_clock(monkeypatch)
    brain, backend, result = approved_type_line_with_a_key_after_the_prompt(keycode, delay_s)
    assert "".join(e.text for e in backend.posted) == "x" * 45
    assert brain.takeovers == 0 and "typing interrupted" not in (result.summary or "")


@pytest.mark.parametrize("clock", ["fine", "windows"])
def test_a_late_return_the_busy_loop_handles_after_the_grace_window_is_still_the_answer(clock, monkeypatch):
    # The Return comes 20 ms after the prompt closed, but the loop is busy
    # posting the first chunk for 0.25 s and handles its callback only then,
    # past ANSWER_GRACE_S. The window counts from when the key was pressed
    # (on the monitor's thread), not from when the loop got to it: a slow
    # or loaded machine must not cut the approved line.
    if clock == "windows":
        as_windows_clock(monkeypatch)
    keycode = min(RETURN_KEYCODES)
    brain, backend, result = approved_type_line_with_a_key_after_the_prompt(keycode, 0.02, pace_s=0.25)
    assert "".join(e.text for e in backend.posted) == "x" * 45
    assert brain.takeovers == 0 and "typing interrupted" not in (result.summary or "")


def test_another_key_the_busy_loop_handles_late_is_still_a_takeover():
    # The same late handling for a key that is not Return: still a takeover.
    brain, backend, result = approved_type_line_with_a_key_after_the_prompt(0, 0.02, pace_s=0.25)
    assert len("".join(e.text for e in backend.posted)) < 45
    assert brain.takeovers == 1 and result.status == "stopped"


@pytest.mark.parametrize("delay_s", [0.01, 0.03])
def test_another_key_just_after_the_prompt_still_interrupts_the_line(delay_s):
    # "a" (keycode 0) inside the 0.1 s window is a takeover, not the answer.
    brain, backend, result = approved_type_line_with_a_key_after_the_prompt(0, delay_s)
    assert len("".join(e.text for e in backend.posted)) < 45
    assert brain.takeovers == 1 and result.status == "stopped"


def test_failed_cli_open_cannot_type_in_the_previous_app():
    script = 'open "Example"\ntype "sample"\npress return\ndone "filled"\n'
    brain, provider, backend, _ = make(script, dry_run=False, max_turns=1, app_response_timeout_s=0.01)
    # The CLI's real open refusal, still with the recording DryRunBackend.
    brain.executor.live = True
    provider.chunk = len(script)  # every line is already queued when open fails
    result = asyncio.run(brain.run("fill the form"))
    assert backend.posted == []
    assert result.status == "stopped" and "open" in result.summary
    assert [t.command for t in result.timings] == ['open "Example"']
    assert "needs the Freefall app client" in result.timings[0].extra["error"]


def test_declined_step_does_not_run_following_keys_or_retry():
    asked = []

    async def decline(cmd, verdict):
        asked.append(cmd.verb)
        return False

    script = 'type "sample"\npress tab\ndone "filled"\n'
    brain, provider, backend, _ = make(
        script, decider=FakeDecider({"risk": 4}), dry_run=False, app_response_timeout_s=0.01
    )
    brain.gate.live = True
    brain.gate.confirm = decline
    result = asyncio.run(brain.run("fill the form"))
    assert asked == ["type"] and backend.posted == []
    assert result.status == "stopped" and len(provider.calls) == 1
    assert [t.extra["verdict"] for t in result.timings] == ["deny"]


def test_typing_no_at_the_prompt_does_not_trigger_another_attempt():
    brain, provider, backend, _ = make(
        'type "sample"\n', decider=FakeDecider({"risk": 4}), dry_run=False, app_response_timeout_s=0.01
    )

    async def decline(cmd, verdict):
        # The input monitor also sees the user's answer in the terminal.
        brain.interrupt("user key_down")
        return False

    brain.gate.live = True
    brain.gate.confirm = decline
    result = asyncio.run(brain.run("fill the form"))
    assert result.status == "stopped" and len(provider.calls) == 1
    assert backend.posted == []


def test_a_declined_release_still_lets_go_where_the_mouse_went_down_before_the_run_stops():
    # The stop comes after the refused release's own let-go, which it
    # would otherwise skip as interrupted.
    async def decline(cmd, verdict):
        return False

    script = 'move 10 72\nhold mouse\nmove 70 74\nrelease mouse\npress tab\ndone "x"\n'
    brain, provider, backend, _ = make(script, decider=ReleaseIsRisky(), dry_run=False, app_response_timeout_s=0.01)
    brain.gate.live = True
    brain.gate.confirm = decline
    result = asyncio.run(brain.run("drag"))
    lines = [t.command for t in result.timings]
    assert result.status == "stopped" and result.summary == "release denied", result.summary
    # The refused release moved back to the press point and let go there.
    assert lines[-2:] == ["move 10 72  [release where pressed]", "release mouse  [release where pressed]"], lines
    kinds = [e.kind for e in backend.posted]
    assert kinds.count("mouse_down") == 1 and kinds[-1] == "mouse_up"
    assert "key_down" not in kinds  # press tab never ran


class ReleaseIsRisky(FakeDecider):
    """Scores only the release as risky, so the hold runs and the release asks."""

    async def decide(self, questions, *, text="", images=(), state=None):
        self.answers = {"risk": 4 if "Proposed action: release" in text else 0, "step_done": 0.0}
        return await super().decide(questions, text=text, images=images, state=state)


class PressIsRisky(FakeDecider):
    async def decide(self, questions, *, text="", images=(), state=None):
        self.answers = {"risk": 4 if "Proposed action: press" in text else 0, "step_done": 0.0}
        return await super().decide(questions, text=text, images=images, state=state)


DRAG = "move 10 72\nhold mouse\nmove 70 74\n"


def lets_go_where_it_went_down(posted):
    """The button went down after the first move; a stop drags it back
    there and lets go there, not where the drag had got to."""
    down = posted[0]  # the first move: where `hold mouse` pressed
    assert down.kind == "mouse_move"
    assert [e.kind for e in posted].count("mouse_down") == 1
    back, up = posted[-2:]
    assert (back.kind, up.kind) == ("mouse_drag", "mouse_up"), [e.describe() for e in posted]
    assert (back.x, back.y) == (up.x, up.y) == (down.x, down.y)


def test_a_declined_line_mid_drag_stops_the_run_and_lets_go_where_the_mouse_went_down():
    # The stop used to come before the let-go, so the executor refused the
    # move back and the button went up where the drag had got to.
    async def decline(cmd, verdict):
        return False

    brain, provider, backend, _ = make(
        DRAG + 'press a\ndone "x"\n', decider=PressIsRisky(), dry_run=False, app_response_timeout_s=0.01
    )
    brain.gate.live = True
    brain.gate.confirm = decline
    result = asyncio.run(brain.run("drag"))
    assert result.status == "stopped" and result.summary == "press denied"
    lets_go_where_it_went_down(backend.posted)


def test_esc_twice_mid_drag_lets_go_where_the_mouse_went_down():
    script = DRAG + 'wait 200\nmove 90 74\ndone "x"\n'
    brain, provider, backend, _ = make(script, dry_run=False, app_response_timeout_s=0.01)
    post = backend.post

    def post_then_esc(ev):
        post(ev)
        if ev.kind == "mouse_drag" and not brain.killswitch.stopped:
            brain.killswitch.trigger("Esc pressed twice")  # mid-drag, over whatever is under it

    backend.post = post_then_esc
    result = asyncio.run(brain.run("drag"))
    assert result.status == "stopped"
    lets_go_where_it_went_down(backend.posted)


def test_release_all_after_a_stop_still_moves_back_first():
    brain, provider, backend, _ = make('done "x"\n', dry_run=False)
    ex = brain.executor
    frame = brain.ring.newest()

    async def go():
        for line in ("move 10 72", "hold mouse", "move 70 74"):
            await ex.execute(parse_line(line, width=frame.width, height=frame.height), frame)
        brain.killswitch.trigger("screen capture failed")  # #337 calls release_all at once
        return ex.release_all()

    released = asyncio.run(go())
    assert [e.kind for e in released] == ["mouse_drag", "mouse_up"]
    lets_go_where_it_went_down(backend.posted)
    assert ex.pressed_at is None and ex.held.button is None


def test_a_release_all_line_still_lets_go_where_the_pointer_is():
    brain, provider, backend, _ = make(DRAG + 'release all\ndone "x"\n', dry_run=False, app_response_timeout_s=0.01)
    asyncio.run(brain.run("drag and drop"))
    kinds = [e.kind for e in backend.posted]
    assert kinds == ["mouse_move", "mouse_down", "mouse_drag", "mouse_up"], kinds
    assert backend.posted[-1].x is None  # up where the drag ended, as planned


def test_takeover_while_the_gate_decides_skips_the_typing_line():
    # From dev #202 (Platform): the user takes over while the safety gate is
    # still judging a `type` line. Fake input and a fake decider only;
    # nothing reaches the OS.
    class TakeoverDuringRisk(FakeDecider):
        brain = None

        async def decide(self, questions, **kw):
            if self.brain is not None and any(q.name == "risk" for q in questions):
                self.brain.interrupt("user mouse_move")
                await asyncio.sleep(0)
            return await super().decide(questions, **kw)

    decider = TakeoverDuringRisk({"risk": 0, "step_done": 0.9})
    script = 'type "' + "x" * 45 + '"\npress return\ndone "filled"\n'
    brain, provider, backend, _ = make(script, decider=decider, dry_run=False, app_response_timeout_s=0.01)
    decider.brain = brain
    provider.chunk = len(script)
    brain.executor.live = True
    asyncio.run(brain.run("fill the form"))
    assert backend.posted == []
    assert any(line.endswith("(skipped: interrupted)") and line.startswith("type") for line in brain.confirmed)
