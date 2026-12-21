"""Drawing with the mouse: never a signature, and a stroke limit in code.

Follow-up to #252. Drawing a signature signs for the user, so the prompt no
longer offers a signature box as a place to draw and says a signature is never
drawn without the user's explicit confirmation. And the prompt's "at most 6"
lines per turn was only text, which a drawing may pass: the brain now enforces
MAX_STROKES_PER_TURN strokes and MAX_STROKE_POINTS move points per stroke where
lines run. Unit tests only (no Drive run on a real desktop).
"""

import asyncio
import re

import pytest

from freefall.brain.prompt import DRAW_IN_APP, system_prompt
from freefall.commands import MAX_STROKE_POINTS, MAX_STROKES_PER_TURN
from freefall.config import Config
from freefall.providers.fake import FakeProvider
from freefall.server.session import Session
from freefall.types import Frame
from freefall.decide.fake import FakeDecider
from test_brain import _live as _brain_live
from test_brain import _screen_moves_after_each_action


def _live(script, **cfg):
    """A live run whose screen changes after each action and whose verifier
    agrees, so `done` ends a run once it is reached."""
    out = _brain_live(script, decider=FakeDecider({"risk": 0, "step_done": 0.9}), early_done_threshold=None, **cfg)
    _screen_moves_after_each_action(out[0])
    return out


def _drags(n, y=300):
    return "".join(f"drag {100 + 10 * i} {y} {150 + 10 * i} {y + 40}\n" for i in range(n))


def _downs(backend):
    return sum(e.kind == "mouse_down" for e in backend.posted)


def _ups(backend):
    return sum(e.kind == "mouse_up" for e in backend.posted)


# ---------------------------------------------------------------- signatures


def test_the_limits_are_six_strokes_and_forty_points():
    assert (MAX_STROKES_PER_TURN, MAX_STROKE_POINTS) == (6, 40)


def test_no_signature_is_offered_as_a_place_to_draw():
    examples = re.search(r"To draw in an app \(([^)]*)\)", DRAW_IN_APP).group(1)
    assert "sign" not in examples.lower()
    assert "signature box)" not in DRAW_IN_APP


@pytest.mark.parametrize("platform", ["macos", "windows", "linux"])
@pytest.mark.parametrize("draw", [True, False])
def test_the_acting_prompt_never_draws_a_signature_without_confirmation(platform, draw):
    prompt = system_prompt(platform=platform, app_client=True, draw=draw)
    assert "Never draw a signature or initials" in prompt
    assert "that signs for the user" in prompt
    assert "only after the user explicitly confirms" in prompt


@pytest.mark.parametrize("platform", ["macos", "windows", "linux"])
def test_the_prompt_states_the_limits_the_code_enforces(platform):
    prompt = system_prompt(platform=platform, app_client=True)
    assert f"at most {MAX_STROKES_PER_TURN} strokes and {MAX_STROKE_POINTS} move points in one stroke" in prompt


def test_guide_mode_gets_neither_line():
    prompt = system_prompt(guide=True, platform="macos")
    assert "signature" not in prompt.lower() and "strokes" not in prompt


# ------------------------------------------------------------ strokes a turn


def test_the_seventh_drag_of_a_turn_is_skipped_and_the_run_goes_on():
    brain, provider, backend, _ = _live(
        [_drags(MAX_STROKES_PER_TURN + 1) + 'done "drew it"\n', 'done "drew it"\n'], max_turns=3
    )
    result = asyncio.run(brain.run("draw a picket fence in the canvas"))
    assert _downs(backend) == _ups(backend) == MAX_STROKES_PER_TURN
    # The `done` after the skipped stroke did not end that turn: the drawing
    # was not finished. The model was told and finished on the next turn.
    assert result.status == "done" and result.turns == 2
    told = provider.calls[1]["messages"][1].content
    assert f"more than {MAX_STROKES_PER_TURN} strokes in one turn" in told
    assert "draw the rest now" in told
    assert any("skipped: more than 6 strokes" in c for c in brain.confirmed)


def test_six_drags_a_turn_all_run_and_the_count_starts_over_each_turn():
    brain, _, backend, _ = _live(
        [_drags(MAX_STROKES_PER_TURN), _drags(MAX_STROKES_PER_TURN, y=500), 'done "drew it"\n'],
        max_turns=4,
    )
    result = asyncio.run(brain.run("draw two rows of lines"))
    assert result.status == "done" and _downs(backend) == 2 * MAX_STROKES_PER_TURN
    assert not any("skipped" in c for c in brain.confirmed)


def test_a_held_path_counts_as_one_stroke_like_a_drag():
    path = "move 400 400\nhold mouse left\nmove 420 410\nmove 440 420\nrelease mouse\n"
    script = _drags(MAX_STROKES_PER_TURN - 1) + path + "drag 10 10 60 60\n"
    brain, _, backend, _ = _live([script, 'done "ok"\n'], max_turns=3)
    asyncio.run(brain.run("sketch"))
    # Five drags and the held path ran; the seventh stroke did not.
    assert _downs(backend) == _ups(backend) == MAX_STROKES_PER_TURN
    assert any(c.startswith("drag 10 10 60 60 (skipped") for c in brain.confirmed)


def test_lines_after_the_limit_are_skipped_but_a_release_of_held_keys_runs():
    script = "hold shift\n" + _drags(MAX_STROKES_PER_TURN + 1) + 'type "x"\nrelease shift\n'
    brain, _, backend, _ = _live([script, 'done "ok"\n'], max_turns=3)
    asyncio.run(brain.run("draw with shift held"))
    assert not any(e.kind == "unicode" for e in backend.posted)  # type "x" was skipped
    assert any(e.kind == "key_up" and e.key == "shift" for e in backend.posted)
    assert any(c.startswith('type "x" (skipped: an earlier line went past') for c in brain.confirmed)


def test_a_hold_past_the_limit_never_presses_and_its_release_is_skipped():
    script = _drags(MAX_STROKES_PER_TURN) + "move 500 500\nhold mouse left\nmove 520 520\nrelease mouse\n"
    brain, _, backend, _ = _live([script, 'done "ok"\n'], max_turns=3)
    asyncio.run(brain.run("draw"))
    assert _downs(backend) == _ups(backend) == MAX_STROKES_PER_TURN
    assert brain._held_at is None and "mouse" not in brain.gate.held
    assert any(c.startswith("release mouse (skipped") for c in brain.confirmed)


# ------------------------------------------------------- points in one stroke


def _path(points, x0=100, y=400):
    return (
        f"move {x0} {y}\nhold mouse left\n"
        + "".join(f"move {x0 + 5 * (i + 1)} {y + (i % 3)}\n" for i in range(points))
        + "release mouse\n"
    )


def test_a_stroke_of_forty_points_runs_whole():
    brain, _, backend, _ = _live([_path(MAX_STROKE_POINTS) + 'done "ok"\n'], max_turns=1)
    result = asyncio.run(brain.run("draw a wave"))
    assert result.status == "done"
    kinds = [e.kind for e in backend.posted]
    down, up = kinds.index("mouse_down"), kinds.index("mouse_up")
    assert len([k for k in kinds[down:up] if k in ("mouse_drag", "mouse_move")]) == MAX_STROKE_POINTS


def test_the_forty_first_point_is_skipped_and_the_button_is_still_let_go():
    script = _path(MAX_STROKE_POINTS + 5) + "drag 10 10 60 60\n"
    brain, provider, backend, _ = _live([script, 'done "ok"\n'], max_turns=3)
    result = asyncio.run(brain.run("draw a long wave"))
    kinds = [e.kind for e in backend.posted]
    assert kinds.count("mouse_down") == kinds.count("mouse_up") == 1  # the drag after it was skipped
    down, up = kinds.index("mouse_down"), kinds.index("mouse_up")
    assert len([k for k in kinds[down:up] if k in ("mouse_drag", "mouse_move")]) == MAX_STROKE_POINTS
    assert brain._held_at is None and "mouse" not in brain.gate.held
    assert result.status == "done"
    assert f"more than {MAX_STROKE_POINTS} move points in one stroke" in provider.calls[1]["messages"][1].content


def test_moves_with_no_button_held_are_not_points():
    moves = "".join(f"move {100 + i} 200\n" for i in range(MAX_STROKE_POINTS + 10))
    brain, _, backend, _ = _live([moves + 'done "ok"\n'], max_turns=1)
    result = asyncio.run(brain.run("hover along the row"))
    assert result.status == "done" and not any("skipped" in c for c in brain.confirmed)


# ------------------------------------------------------------ the app session


def _session(mode):
    s = Session(Config(provider="fake", decider="fake"))
    s.local = False
    s.mode, s.consent, s.modes = mode, True, {"dry-run", "background", "drive"}
    s.ring.push(Frame(b"test", 80, 60, 0))
    return s


def test_in_the_app_a_skipped_stroke_gets_no_command_id_and_does_not_stop_the_task():
    """In the app a denied line stops the task. A stroke past the limit is not
    a denial: it never reaches the client, and the task goes on next turn."""

    async def run():
        s = _session("drive")
        sent, events = [], []

        async def emit(kind, **data):
            events.append(kind)

        async def request(key, kind, timeout, *, cmds):
            sent.append(cmds[0]["line"])
            return {"ok": True}

        s.emit, s.request = emit, request
        lines = "".join(f"drag {2 + i} 5 {2 + i} 30\n" for i in range(MAX_STROKES_PER_TURN + 2))
        try:
            brain = s.brain(model=FakeProvider(script=[lines, 'done "drew it"\n']))
            result = await brain.run("draw lines")
            return result, sent, brain
        finally:
            await s.close()

    result, sent, brain = asyncio.run(run())
    assert len([line for line in sent if line.startswith("drag")]) == MAX_STROKES_PER_TURN
    assert result.status == "done" and not brain.killswitch.stopped
