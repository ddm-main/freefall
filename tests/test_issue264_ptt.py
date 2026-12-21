"""Issue #264: push to talk must never answer with the generic bad_event."""

import asyncio

from test_server import HEADER, client, send, until

# Not silence: the brain never transcribes a silent recording.


def voiced(n):
    return b"\x00\x10\x00\xf0" * (n // 4)


def test_quick_tap_without_audio_is_not_a_bad_event():
    async def run():
        async with client() as (ws, s):
            await send(ws, "input.audio.end", pointer=dict(x=1, y=2))
            err = await until(ws, "error")
            assert err["code"] == "audio_empty", err
            # The session still works afterwards.
            await ws.send(HEADER.pack(2, 0, 1) + voiced(160))
            await send(ws, "input.audio.end")
            await until(ws, "task.updated", title="search")

    asyncio.run(run())


def test_talk_while_transcribing_is_reported_and_does_not_leak_audio(monkeypatch):
    gate = asyncio.Event()
    calls = []

    class SlowSTT:
        name = "fake:slow"

        async def transcribe(self, pcm, rate):
            calls.append(len(pcm))
            if len(calls) == 1:
                await gate.wait()
            return ""

    monkeypatch.setattr("freefall.server.session.make_stt", lambda *a, **kw: SlowSTT())

    async def run():
        async with client() as (ws, s):
            await ws.send(HEADER.pack(2, 0, 1) + voiced(160))
            await send(ws, "input.audio.end")
            await asyncio.sleep(0.05)
            await ws.send(HEADER.pack(2, 0, 2) + voiced(320))
            await send(ws, "input.audio.end")
            err = await until(ws, "error")
            assert err["code"] == "audio_busy", err
            gate.set()
            await asyncio.sleep(0.05)
            # The next utterance carries only its own audio.
            await ws.send(HEADER.pack(2, 0, 3) + voiced(480))
            await send(ws, "input.audio.end")
            await asyncio.sleep(0.05)

    asyncio.run(run())
    assert calls == [160, 480], calls
