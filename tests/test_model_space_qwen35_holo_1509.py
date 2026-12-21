"""Qwen3.5 and Holo3.1 point on a 0-1000 grid, not in pixels (public #1509).

Served through Ollama, LM Studio, vLLM or any OpenAI-compatible server, these
models used to fall to the pixel default, so `click 500 500` on a 1920x1080
frame landed at (500, 500) instead of the frame's centre. Each case goes from
the model id to the pixels the client receives.
"""

import pytest

from freefall.commands import NORM1000, PIXELS, Command, coordinate_space, parse_all
from freefall.config import Config
from freefall.providers import get_provider

W, H = 1920, 1080


def click_for(spec: str, line: str = "click 500 500") -> tuple[str, dict]:
    space = coordinate_space(get_provider(spec, Config()), "auto")
    [cmd] = parse_all(line, width=W, height=H, space=space)
    assert isinstance(cmd, Command)
    return space, cmd.args


@pytest.mark.parametrize(
    "spec",
    ["ollama:qwen3.5:4b", "ollama:qwen3.5:9b-q4_K_M", "lmstudio:Qwen/Qwen3.5-9B", "vllm:qwen3.5"],
)
def test_qwen35_points_on_the_grid_and_lands_in_frame_pixels(spec):
    space, args = click_for(spec)
    assert space == NORM1000
    assert (args["x"], args["y"]) == (960, 540)


@pytest.mark.parametrize(
    "spec",
    ["ollama:ahmadwaqar/holo-3.1:4b-q4", "vllm:Hcompany/Holo3.1-4B", "openai-compatible:holo3"],
)
def test_holo31_points_on_the_grid_and_lands_in_frame_pixels(spec):
    space, args = click_for(spec)
    assert space == NORM1000
    assert (args["x"], args["y"]) == (960, 540)
    # A point past the frame's 1000 px is reachable only through the grid.
    _, far = click_for(spec, "click 900 900")
    assert (far["x"], far["y"]) == (1728, 972)


@pytest.mark.parametrize(
    "spec",
    ["ollama:qwen2.5vl:7b", "ollama:qwen3:4b", "ollama:qwen3.50-fake", "ollama:holo1.5:7b", "ollama:holonet"],
)
def test_pixel_models_are_unchanged(spec):
    space, args = click_for(spec)
    assert space == PIXELS
    assert (args["x"], args["y"]) == (500, 500)


def test_config_override_still_wins():
    provider = get_provider("ollama:qwen3.5:4b", Config())
    assert coordinate_space(provider, "pixels") == PIXELS
