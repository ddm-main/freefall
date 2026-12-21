"""A push-to-talk recognizer can take time to close after cancellation."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from freefall.config import Config
from freefall.providers.fake import FakeProvider
from freefall.server.session import HEADER, Session

from test_server import frame


@pytest.mark.parametrize("scope", ["escape", "user-input"])
def test_stop_cancels_the_planner_before_waiting_for_speech_cleanup(monkeypatch, scope):
    async def run():
        planning = asyncio.Event()
        transcribing = asyncio.Event()
        cleaning_up = asyncio.Event()
        settled = asyncio.Event()
        commands = []

        class Planner(FakeProvider):
            async def stream(self, *args, **kwargs):
                planning.set()
                await cleaning_up.wait()
                yield "click 12 20\n"

        async def transcribe(pcm, rate):
            transcribing.set()
            try:
                await asyncio.Future()
            finally:
                # Hold cleanup until the planner exits or sends the late command.
                cleaning_up.set()
                await settled.wait()

        async def send(raw):
            event = json.loads(raw)
            if event["type"] == "computer.commands":
                commands.extend(c["line"] for c in event["data"]["cmds"])
                settled.set()

        monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: Planner())
        monkeypatch.setattr("freefall.server.session.make_stt", lambda *_: SimpleNamespace(transcribe=transcribe))
        session = Session(Config(provider="fake", decider="fake", stt="fake"), ws=SimpleNamespace(send=send))
        try:
            await session.receive(frame())
            task = await session.start("find the calendar", user=True)
            session.job.add_done_callback(lambda _: settled.set())
            await planning.wait()
            await session.receive(HEADER.pack(2, 0.6, 1) + b"\x00\x20" * 2400)
            await session.receive(json.dumps({"type": "input.audio.end", "data": {}}))
            await transcribing.wait()
            nack = {"scope": scope, "cmd_ids": [], "released": ["shift"] if scope == "user-input" else []}
            await session.receive(json.dumps({"type": "computer.input.nack", "data": nack}))

            assert not commands
            assert session.job.done() and session.transcription.done()
            assert session.describe(session.tasks.get(task["task_id"]))["state"] == "stopped"
            assert not session.pending and not session.turn_busy()
        finally:
            settled.set()
            await session.close()

    asyncio.run(asyncio.wait_for(run(), 3))
