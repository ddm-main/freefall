"""Drive mode: the planner knows it can draw with the mouse, and gets 10 turns.

Gemini Flash Lite answered "I can't draw" to a Drive task that asked for a
drawing: nothing in the prompt said a drag draws. And 4 of 14 real Drive runs
stopped at the old 6-turn limit before finishing. Drive is tested here with
unit tests only (no Drive run on a real desktop).
"""

import asyncio
import json

import pytest

from freefall.brain.prompt import DRAW_IN_APP, DRAW_SECTION, system_prompt
from freefall.cli import _config_from_args, build_parser
from freefall.config import DEFAULT_MAX_TURNS, DRIVE_MAX_TURNS, Config, ConfigError, load_config
from freefall.providers.fake import FakeProvider
from freefall.server.session import Session
from freefall.types import Frame
from test_brain import _clicks, _live, _screen_moves_after_each_action

# ---------------------------------------------------------------- the prompt


@pytest.mark.parametrize("platform", ["macos", "windows", "linux"])
@pytest.mark.parametrize("draw", [True, False])
@pytest.mark.parametrize("space", ["pixels", "norm1000"])
def test_the_acting_prompt_says_the_model_can_draw_with_the_mouse(platform, draw, space):
    prompt = system_prompt(space, platform=platform, app_client=True, draw=draw)
    assert DRAW_IN_APP in prompt
    assert "You can draw." in prompt and "Never reply that you cannot draw." in prompt
    # The commands it names are the ones the command list offers.
    for command in ("drag X1 Y1 X2 Y2", "hold mouse left", "move X Y", "release mouse"):
        assert command in prompt
    assert "hold mouse [left|right|middle] | release mouse" in prompt
    # It sits with the other working rules, after the command list.
    assert prompt.index("How to work:") < prompt.index("You can draw.")


def test_the_overlay_section_is_not_mistaken_for_the_way_to_draw():
    prompt = system_prompt(platform="macos", app_client=True, draw=True)
    assert DRAW_SECTION in prompt
    assert "Marking up the user's screen (an overlay" in prompt
    assert "to draw in the app itself, use the mouse" in prompt
    assert "Drawing on the user's screen" not in prompt


@pytest.mark.parametrize("draw", [True, False])
def test_guide_mode_never_acts_so_it_gets_no_mouse_drawing(draw):
    prompt = system_prompt(guide=True, platform="macos", draw=draw)
    assert "You can draw." not in prompt and "hold mouse left" not in prompt


def test_a_drawing_path_in_the_prompt_parses_and_runs_as_a_drag():
    """The lines the prompt teaches post a press, moves with the button down,
    and one release."""
    path = "hold mouse left\nmove 120 200\nmove 160 180\nmove 200 200\nrelease mouse\n"
    brain, _, backend, _ = _live(["move 100 200\n" + path + 'done "drew it"\n'], max_turns=1)
    asyncio.run(brain.run("draw a curve in the canvas"))
    kinds = [e.kind for e in backend.posted]
    assert kinds.count("mouse_down") == 1 and kinds.count("mouse_up") == 1
    down, up = kinds.index("mouse_down"), kinds.index("mouse_up")
    assert down < up and len([k for k in kinds[down:up] if k in ("mouse_drag", "mouse_move")]) >= 3


# ---------------------------------------------------------------- turn limit


def test_drive_gets_ten_turns_and_other_modes_keep_six():
    cfg = Config()
    assert (DEFAULT_MAX_TURNS, DRIVE_MAX_TURNS) == (6, 10)
    assert cfg.turns_for("drive") == 10
    for mode in ("dry-run", "background", "guide"):
        assert cfg.turns_for(mode) == 6


@pytest.mark.parametrize("turns", [1, 4, 6, 25])
def test_the_users_own_max_turns_wins_in_every_mode(turns):
    cfg = Config(max_turns=turns)
    for mode in ("drive", "dry-run", "background", "guide"):
        assert cfg.turns_for(mode) == turns


def test_max_turns_from_the_config_file_env_and_cli_still_apply(tmp_path, monkeypatch):
    toml = tmp_path / "t.toml"
    toml.write_text("max_turns = 4\n", encoding="utf-8")
    assert load_config(toml).turns_for("drive") == 4
    monkeypatch.setenv("FREEFALL_MAX_TURNS", "8")
    assert load_config(toml).turns_for("drive") == 8
    args = build_parser().parse_args(["run", "--config", str(toml), "--max-turns", "3", "--text", "x"])
    assert _config_from_args(args).turns_for("drive") == 3


def test_a_negative_max_turns_is_refused(tmp_path):
    toml = tmp_path / "t.toml"
    toml.write_text("max_turns = -1\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="max_turns"):
        load_config(toml)


def _session(mode, **cfg):
    s = Session(Config(provider="fake", decider="fake", **cfg))
    s.local = False
    s.mode, s.consent, s.modes = mode, True, {"dry-run", "background", "drive"}
    s.ring.push(Frame(b"test", 80, 60, 0))
    return s


@pytest.mark.parametrize(
    "mode, cfg, turns",
    [
        ("drive", {}, 10),
        ("background", {}, 6),
        ("dry-run", {}, 6),
        ("drive", {"max_turns": 5}, 5),
        ("background", {"max_turns": 12}, 12),
    ],
)
def test_the_app_session_gives_the_brain_the_modes_turn_limit(mode, cfg, turns):
    async def run():
        s = _session(mode, **cfg)
        try:
            return s.brain(model=FakeProvider(script='done "x"\n')).cfg.max_turns
        finally:
            await s.close()

    assert asyncio.run(run()) == turns


# ----------------------------------------- runaway runs still stop at 10 turns


def test_the_repeat_detector_still_stops_a_ten_turn_run_at_turn_three():
    brain, provider, backend, _ = _live("click 746 519\n", max_turns=DRIVE_MAX_TURNS)
    result = asyncio.run(brain.run("open the video"))
    assert result.status == "stuck" and result.turns == 3
    assert len(provider.calls) == 3 and _clicks(backend) == 2


def test_a_run_that_keeps_changing_the_screen_stops_at_ten_turns():
    brain, _, backend, _ = _live("click 900 700\n", max_turns=DRIVE_MAX_TURNS)
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run("finish the setup wizard"))
    assert result.status == "max_turns" and result.turns == 10 and _clicks(backend) == 10


def test_esc_twice_stops_a_ten_turn_run():
    brain, _, backend, _ = _live("click 900 700\n", max_turns=DRIVE_MAX_TURNS)
    _screen_moves_after_each_action(brain)

    async def go():
        async def press_esc_twice():
            while _clicks(backend) < 2:
                await asyncio.sleep(0)
            assert not brain.killswitch.on_escape(100.0)
            assert brain.killswitch.on_escape(100.4)

        esc = asyncio.create_task(press_esc_twice())
        result = await brain.run("finish the setup wizard")
        await esc
        return result

    result = asyncio.run(go())
    assert result.status == "stopped" and result.turns < DRIVE_MAX_TURNS
    assert brain.killswitch.reason == "Esc pressed twice"


def test_the_apps_esc_twice_stops_a_drive_task_with_the_default_turns():
    """The app reports Esc twice as computer.input.nack scope=escape; the
    session cancels the running Drive task long before turn 10."""

    async def run():
        s = _session("drive")
        sent, escape = [], []

        async def emit(kind, **data):
            pass

        async def request(key, kind, timeout, *, cmds):
            sent.append(cmds[0]["line"])
            if len(sent) == 2:
                nack = {"type": "computer.input.nack", "data": {"scope": "escape", "cmd_ids": [], "released": []}}
                escape.append(asyncio.ensure_future(s.receive(json.dumps(nack))))
            return {"ok": True}

        s.emit, s.request = emit, request
        try:
            brain = s.brain(model=FakeProvider(script=[f"click {10 * i} 10\n" for i in range(1, 20)]))
            assert brain.cfg.max_turns == DRIVE_MAX_TURNS
            s.job = asyncio.create_task(brain.run("click along the row"))
            await asyncio.gather(s.job, return_exceptions=True)
            await asyncio.gather(*escape)
            return s.job.cancelled() or s.job.result().status == "stopped", len(sent)
        finally:
            await s.close()

    stopped, clicks = asyncio.run(run())
    assert stopped and clicks < DRIVE_MAX_TURNS
