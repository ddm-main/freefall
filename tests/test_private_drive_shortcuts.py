"""Drive in Private mode (one shared app): system shortcuts and screenshot
chords are refused before they reach the client, with the rest of that turn.
Posted to the system they would type into Spotlight or the app switcher, or
copy the whole screen for a later paste into the shared app."""

import asyncio

import pytest
from brain_host import as_brain_host
from test_brain import make
from test_server import client

from freefall.brain.loop import private_drive_shortcut
from freefall.commands import parse_line


def press(keys):
    return parse_line(f"press {keys}", width=100, height=100)


@pytest.mark.parametrize(
    "keys",
    [
        "cmd+space",
        "cmd+tab",
        "cmd+shift+tab",
        "option+cmd+space",
        "cmd+shift+3",
        "cmd+shift+4",
        "cmd+shift+5",
        "cmd+ctrl+shift+3",
        "cmd+ctrl+shift+4",
        "ctrl+shift+cmd+5",
        "rightcmd+shift+3",
    ],
)
def test_private_drive_refuses_system_shortcuts_and_screenshots(keys):
    assert private_drive_shortcut(press(keys), "macos"), keys


@pytest.mark.parametrize("keys", ["cmd+3", "cmd+shift+6", "cmd+v", "cmd+c", "shift+3", "cmd+shift+t", "return"])
def test_ordinary_shortcuts_still_run(keys):
    assert not private_drive_shortcut(press(keys), "macos"), keys
    assert not private_drive_shortcut(parse_line('type "cmd+shift+3"', width=100, height=100), "macos")


def test_a_screenshot_chord_is_refused_with_the_rest_of_its_turn(monkeypatch):
    as_brain_host(monkeypatch, "macos")
    scripts = [
        'press cmd+ctrl+shift+3\npress cmd+v\ndone "pasted"\n',
        'type "hello"\ndone "typed"\n',
    ]
    brain, provider, backend, _ = make(
        scripts,
        private_drive=True,
        platform="macos",
        app_client=True,
        app_response_timeout_s=0.05,
        early_done_threshold=None,
    )
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("put a screenshot in the note"))
    # Neither the chord nor the paste after it reached the client.
    keys = [e.key for e in backend.posted if e.kind == "key_down"]
    assert "3" not in keys and "v" not in keys
    ctx2 = provider.calls[1]["messages"][1].content
    assert "refused: in Private mode keys go only to the shared app" in ctx2
    assert "(skipped: an earlier line was refused)" in ctx2
    assert result.turns == 2


def test_spotlight_is_refused_in_private_drive(monkeypatch):
    as_brain_host(monkeypatch, "macos")
    brain, provider, backend, _ = make(
        ['press cmd+space\ntype "Terminal"\npress return\ndone "ok"\n', 'done "ok"\n'],
        private_drive=True,
        platform="macos",
        app_client=True,
        app_response_timeout_s=0.05,
        early_done_threshold=None,
    )
    brain.cfg.dry_run = False
    asyncio.run(brain.run("open Terminal"))
    assert backend.posted == []


def test_the_session_sets_private_drive_only_for_drive_with_a_shared_app():
    async def run():
        async with client("drive", drive_consent=True, target_app="FixtureApp", capture="app") as (_, s):
            assert s.brain().cfg.private_drive
        async with client("drive", drive_consent=True, capture="screen") as (_, s):
            assert not s.brain().cfg.private_drive
        async with client("background", target_app="FixtureApp", capture="app") as (_, s):
            assert not s.brain().cfg.private_drive

    asyncio.run(run())
