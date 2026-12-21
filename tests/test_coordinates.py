"""Per-provider coordinate conventions: Gemini points on a 0-1000 grid.

The numbers below are the lines Gemini 3.1 Flash Lite actually wrote in the
live FixtureApp benchmark, for the search field (center 361 220 in the
872x576 app crop, 1036 653 in the 1280x831 full-display frame) and the
Search button (749 220 in the crop).
"""

import asyncio

import pytest

from freefall.brain import Brain, BrainConfig, system_prompt
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.commands import (
    NORM1000,
    PIXELS,
    Command,
    LineParser,
    Rejected,
    coordinate_space,
    parse_all,
    parse_line,
)
from freefall.config import Config
from freefall.decide.fake import FakeDecider
from freefall.providers import get_provider
from freefall.providers.fake import FakeProvider
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.types import Frame
from brain_host import as_brain_host


@pytest.fixture(autouse=True)
def _mac_brain(monkeypatch):
    # The gates in this file name macOS: the brain reads key names like a Mac
    # on every runner (tests/conftest.py).
    as_brain_host(monkeypatch, "macos")


def one(text, w, h, space=NORM1000):
    (p,) = parse_all(text, width=w, height=h, space=space)
    assert isinstance(p, Command), p
    return p


# ------------------------------------------------------------------ parsing
def test_grid_points_land_on_the_fixture_in_the_app_crop():
    field = one("click 414 384 left\n", 872, 576)
    assert (field.args["x"], field.args["y"]) == (361, 221)
    assert field.raw == "click 361 221 left"  # what the gate, logs and client see
    assert field.source == "click 414 384 left"  # what the model wrote
    button = one("click 858 384 left\n", 872, 576)
    assert (button.args["x"], button.args["y"]) == (748, 221)


def test_grid_points_land_on_the_fixture_in_the_full_frame():
    field = one("click 809 786 left\n", 1280, 831)
    assert (field.args["x"], field.args["y"]) == (1035, 653)
    assert field.raw == "click 1035 653 left"


def test_pixels_space_is_unchanged():
    p = one("click 414 384 left\n", 872, 576, space=PIXELS)
    assert (p.args["x"], p.args["y"]) == (414, 384) and p.source is None and p.as_written == p.raw


def test_grid_bounds_and_edges():
    # The grid is 0..1000 whatever the frame size; 1000 maps to the last pixel.
    edge = one("click 1000 1000\n", 872, 576)
    assert (edge.args["x"], edge.args["y"]) == (871, 575)
    origin = one("move 0 0\n", 872, 576)
    assert (origin.args["x"], origin.args["y"]) == (0, 0)
    # Off the grid is rejected even though 1200 would fit in 1280 pixels.
    (bad,) = parse_all("click 1200 5\n", width=1280, height=831, space=NORM1000)
    assert isinstance(bad, Rejected)


def test_drag_inspect_and_scroll_conversion():
    d = one("drag 0 500 1000 500\n", 872, 576)
    assert d.args == {"x1": 0, "y1": 288, "x2": 871, "y2": 288} and d.raw == "drag 0 288 871 288"
    i = one("inspect 500 500 100 50\n", 872, 576)
    assert i.args == {"x": 436, "y": 288, "w": 87, "h": 29}
    s = one("scroll 500 500 0 300\n", 872, 576)
    # Scroll amounts are an amount, not a place: unchanged.
    assert (s.args["x"], s.args["y"], s.args["dx"], s.args["dy"]) == (436, 288, 0, 300)
    c = one("click 500 500 right x2\n", 872, 576)
    assert c.raw == "click 436 288 right x2"


@pytest.mark.parametrize("tool", ["pen", "marker"])
def test_grid_ink_tracks_the_same_path_as_absolute_points(tool):
    # A single grid step is less than half a pixel on this crop.
    line = f"{tool} 0 0" + " 1 1" * 12 + " -12 -12 @path keep"
    ink = one(line, 320, 180)
    stroke = one("stroke " + " ".join(f"{n} {n}" for n in range(13)) + " 0 0", 320, 180)
    x, y = ink.args["x"], ink.args["y"]
    points = [[x, y]]
    for dx, dy in ink.args["moves"]:
        x, y = x + dx, y + dy
        points.append([x, y])
    assert points == stroke.args["pts"]
    assert ink.as_written == line and ink.raw.endswith("@path keep")


@pytest.mark.parametrize(
    "line",
    [
        "pen 900 500 100 0 -1000 0",
        "marker 500 900 0 100 0 -1000",
        'box 990 990 11 11 "Corner"',
        "highlight 999 500 2 200",
        "ellipse 990 990 11 11",
        "erase 999 500 2 200",
    ],
)
def test_grid_drawings_at_the_edge_still_parse_in_pixels(line):
    drawing = one(line, 1280, 720)
    parsed = parse_line(drawing.raw, width=1280, height=720)
    assert isinstance(parsed, Command), parsed
    assert parsed.args == drawing.args and drawing.as_written == line


@pytest.mark.parametrize("tool", ["line", "arrow"])
def test_grid_line_with_both_ends_in_one_pixel_is_rejected(tool):
    line = f"{tool} 100 100 101 100"
    first, second = parse_all(line + "\nclick 500 500", width=320, height=180, space=NORM1000)
    assert isinstance(first, Rejected) and first.raw == line and first.index == 0
    assert second.raw == "click 160 90 left" and second.index == 1


@pytest.mark.parametrize(
    ("line", "width", "height"),
    [("pen 100 100 300 200 -100 50", 1, 1), ("marker 500 500 1 0 0 1", 320, 180)],
    ids=["one-pixel-frame", "sub-pixel-moves"],
)
def test_grid_ink_that_collapses_to_one_pixel_is_rejected(line, width, height):
    first, second = parse_all(line + "\nclick 500 500", width=width, height=height, space=NORM1000)
    assert isinstance(first, Rejected) and "longer than one pixel" in first.reason, first
    assert first.raw == line and first.index == 0
    assert isinstance(second, Command) and second.index == 1


def test_non_pointer_lines_pass_through():
    t = one('type "Jev"\n', 872, 576)
    assert t.raw == 'type "Jev"' and t.source is None


def test_unknown_space_is_refused():
    with pytest.raises(ValueError):
        LineParser(width=10, height=10, space="percent")


@pytest.mark.parametrize("w,h", [(None, 576), (872, None), (None, None), (0, 576), (872, 0)])
def test_grid_without_frame_size_is_refused(w, h):
    # Grid points that cannot be converted must never pass through as pixels.
    with pytest.raises(ValueError, match="width and height"):
        LineParser(width=w, height=h, space=NORM1000)
    with pytest.raises(ValueError, match="width and height"):
        parse_all("click 414 384\n", width=w, height=h, space=NORM1000)


def test_pixels_without_frame_size_still_parse():
    (p,) = parse_all("click 414 384\n", space=PIXELS)
    assert isinstance(p, Command) and p.args["x"] == 414


# ---------------------------------------------------------- conventions
def test_provider_conventions():
    cfg = Config()
    assert coordinate_space(get_provider("gemini:gemini-3.1-flash-lite", cfg)) == NORM1000
    assert coordinate_space(get_provider("openrouter:google/gemini-3.1-flash-lite", cfg)) == NORM1000
    assert coordinate_space(get_provider("openrouter:anthropic/claude-haiku-5-5", cfg)) == PIXELS
    assert coordinate_space(get_provider("ollama:qwen2.5vl", cfg)) == PIXELS
    assert coordinate_space(get_provider("deepseek:deepseek-flash", cfg)) == NORM1000
    assert coordinate_space(get_provider("gemini-computer-use:gemini-3-computer-use", cfg)) == PIXELS
    assert coordinate_space(FakeProvider()) == PIXELS
    # Config override wins; "auto" defers to the provider.
    gem = get_provider("openrouter:google/gemini-3.1-flash-lite", cfg)
    assert coordinate_space(gem, "pixels") == PIXELS
    assert coordinate_space(gem, "auto") == NORM1000
    with pytest.raises(ValueError):
        coordinate_space(gem, "percent")


@pytest.mark.parametrize(
    "spec,space",
    [
        ("ollama:qwen3-vl:4b-instruct", NORM1000),
        ("lmstudio:Qwen/Qwen3-VL-8B-Instruct-GGUF", NORM1000),
        ("openrouter:qwen/qwen3-vl-32b-instruct", NORM1000),
        ("ollama:qwen2.5vl:7b", PIXELS),
        ("ollama:qwen3:4b", PIXELS),
        ("vllm:Qwen3-VL/custom-pixel-model", PIXELS),
    ],
)
def test_qwen_coordinate_space_follows_the_model(spec, space):
    provider = get_provider(spec, Config())
    assert coordinate_space(provider, "auto") == space
    assert coordinate_space(provider, "pixels") == PIXELS


def test_prompt_names_the_grid_only_for_grid_models():
    assert "0-1000 grid" in system_prompt(NORM1000)
    assert "pixels in the attached screenshot" in system_prompt(PIXELS)
    assert "0-1000 grid" not in system_prompt(PIXELS)


def test_prompt_uses_menus_by_keyboard_and_its_keys_parse(monkeypatch):
    from types import SimpleNamespace
    from freefall import platforms

    monkeypatch.setattr(platforms, "sys", SimpleNamespace(platform="darwin"))
    for space in (PIXELS, NORM1000):
        assert "never by clicking the menu bar" in system_prompt(space)
    for line in ("press cmd+shift+/", "press cmd+,", "press down", "press return"):
        assert isinstance(parse_line(line), Command), line


# -------------------------------------------------------------- end to end
def run_brain(w, h, scripts):
    clock = SessionClock()
    ring = FrameRing()
    ring.push(Frame(b"\xff\xd8jpeg", w, h, clock.now()))
    provider = FakeProvider(script=scripts, chunk=5)
    provider.coordinate_space = NORM1000  # a grid model
    decider = FakeDecider({"risk": 0, "step_done": 0.9})
    ks = KillSwitch()
    brain = Brain(
        provider=provider,
        decider=decider,
        ring=ring,
        executor=Executor(DryRunBackend(), clock, ks),
        gate=SafetyGate(decider, platform="macos"),
        clock=clock,
        killswitch=ks,
        config=BrainConfig(max_turns=2),
        printer=lambda m: None,
    )
    return brain, provider, asyncio.run(brain.run("search for Jev"))


@pytest.mark.parametrize(
    "w,h,line,expected",
    [
        (872, 576, "click 414 384 left", "click 361 221 left"),  # app crop
        (1280, 831, "click 809 786 left", "click 1035 653 left"),  # full display
    ],
)
def test_brain_executes_grid_lines_in_frame_pixels(w, h, line, expected):
    brain, provider, result = run_brain(w, h, [f"{line}\n", 'done "ok"\n'])
    assert result.timings[0].command == expected
    # The model gets the grid back, in its own words, never the pixels.
    ctx2 = provider.calls[1]["messages"][1].content
    assert f"{line} (ok, simulated)" in ctx2 and expected not in ctx2
    assert "0-1000 grid" in provider.calls[0]["messages"][0].content
