"""Background `open` tells the model the app stays behind (public benchmark:
"switch to safari" repeated for 23 s).

In Background mode `open "Safari"` opens the app without bringing it to the
front: that is the mode's promise to the user. A model that reads the screen
sees the old app still in front, and nothing told it why, so it opened the
app again until the repeat guard stopped the run. Now the next turn says the
app is open behind the window in front and keys go to it.
"""

from __future__ import annotations

import asyncio
import json
from io import BytesIO

import pytest
from PIL import Image

from brain_host import as_brain_host
from freefall.config import Config
from freefall.server import Hub
from freefall.server.session import HEADER
from ws_test_server import APP_OWNER_TOKEN, owner_fields, socket_dir, ws_connection

NOTE = "Keys and typing now go to it"  # the feedback after the open, not the mode hint


class Planner:
    name = "fake:test"
    timing = None

    def __init__(self, turns):
        self.turns = list(turns)
        self.told: list[str] = []

    async def stream(self, messages, **kwargs):
        self.told.append("\n".join(str(m.content) for m in messages))
        i = len(self.told) - 1
        yield self.turns[i] if i < len(self.turns) else 'done "ok"\n'


def jpeg(color):
    buf = BytesIO()
    Image.new("RGB", (128, 96), color).save(buf, "JPEG")
    return buf.getvalue()


async def send(ws, kind, **data):
    await ws.send(json.dumps(dict(type=kind, data=data)))


async def run(mode, observed, monkeypatch):
    """One task: the model opens Safari, then says done. The client answers
    the open with `observed`. Returns what the model was told each turn."""
    as_brain_host(monkeypatch, "macos")
    planner = Planner(['open "Safari"\n', 'done "Safari is open"\n'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *a, **k: planner)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")  # never used: the stub plans
    hub = Hub(
        Config(provider="openai:gpt-6-luna", decider="local", stt="fake:search", app_response_timeout_s=0.3),
        owner_token=APP_OWNER_TOKEN,
    )
    seq = 0

    async def frame(ws, color):
        nonlocal seq
        seq += 1
        await ws.send(HEADER.pack(1, float(seq), seq) + jpeg(color))
        await send(ws, "media.frame.meta", seq=seq, display=7)
        await send(ws, "client.state", held=[], frontmost_app="Finder")

    with socket_dir() as tmp:
        async with ws_connection(hub.websocket, tmp + "/ws") as ws:
            await send(
                ws,
                "session.create",
                mode=mode,
                modes=["dry-run", "background", "drive"],
                drive_consent=True,
                **owner_fields(),
                displays=[dict(id=7, width_pt=64, height_pt=48, scale=2, origin=[0, 0])],
            )
            async with asyncio.timeout(3):
                while not hub.sessions:
                    await asyncio.sleep(0.01)
            await frame(ws, "white")
            s = next(iter(hub.sessions))
            await s.ring.wait_first()
            await send(ws, "input.text.append", text="switch to safari")
            async with asyncio.timeout(10):
                while s.job is None:
                    await asyncio.sleep(0.01)
                while not s.job.done():
                    try:
                        event = json.loads(await asyncio.wait_for(ws.recv(), 0.05))
                    except TimeoutError:
                        continue
                    if event["type"] != "computer.commands":
                        continue
                    for c in event["data"]["cmds"]:
                        obs = observed if c["line"].startswith("open") else {"via": "noop"}
                        result = dict(cmd_id=c["cmd_id"], at=float(seq) + 0.5, ok=True, observed=obs)
                        await send(ws, "computer.command.results", results=[result])
                        await frame(ws, "white")  # Finder stays in front: the picture does not change
                await s.job
    return planner.told


def test_background_open_says_the_app_stays_behind_and_keys_go_to_it(monkeypatch):
    told = asyncio.run(run("background", {"via": "workspace", "open": "app"}, monkeypatch))
    assert len(told) >= 2
    assert NOTE not in told[0]
    assert 'open "Safari" ran. In Background mode the app opens but stays behind the window in front' in told[1]
    assert NOTE in told[1] and "Do not open it again" in told[1]
    # The mode hint no longer promises that open switches apps.
    assert "never comes to the front" in told[0] and "switch apps with open" not in told[0]


@pytest.mark.parametrize(
    "mode, observed",
    [
        ("drive", {"via": "workspace", "open": "app", "opened_app": "Safari"}),  # Drive brings it forward
        ("background", {"via": "workspace", "open": "folder"}),  # a folder names no app for keys
        ("background", {"via": "workspace", "open": "url"}),
        ("background", {"via": "workspace"}),  # an older client that does not say what it opened
    ],
)
def test_no_note_when_the_open_does_not_leave_an_app_behind(monkeypatch, mode, observed):
    told = asyncio.run(run(mode, observed, monkeypatch))
    assert not any(NOTE in t for t in told)
