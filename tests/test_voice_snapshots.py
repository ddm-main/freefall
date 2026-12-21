"""Only build partial speech snapshots the voice pipeline can use."""

import asyncio
import time
from types import SimpleNamespace

import pytest

from freefall.audio import EnergyVAD, VoicePipeline, voice

RATE = 16_000
SPEECH = b"\x00\x20" * 1600
SILENCE = bytes(RATE)  # half a second


def test_direct_vad_callers_still_receive_immutable_speech_snapshots():
    vad = EnergyVAD(rate=RATE)
    assert [e.kind for e in vad.feed(SPEECH)] == ["start"]
    (early,) = vad.feed(SPEECH)
    speech, end = vad.feed(SILENCE)
    assert early.kind == speech.kind == "speech" and end.kind == "end"
    assert isinstance(early.pcm, bytes) and early.pcm == SPEECH * 2
    assert speech.pcm == end.pcm == SPEECH * 2 + SILENCE


@pytest.mark.parametrize("blocked", [False, True])
@pytest.mark.parametrize("trailing_silence", [False, True])
def test_pipeline_requests_snapshots_only_when_a_partial_can_start(monkeypatch, blocked, trailing_silence):
    snapshots, requests, finals = [], [], []
    tick = 0

    class RecordingVAD(EnergyVAD):
        def feed(self, pcm, **kwargs):
            events = super().feed(pcm, **kwargs)
            snapshots.extend(len(e.pcm) for e in events if e.kind == "speech")
            return events

    async def transcribe(pcm, rate):
        requests.append(pcm)
        if blocked and len(requests) == 1:
            await asyncio.Future()
        return "speech"

    async def chunks():
        nonlocal tick
        for _ in range(11):
            tick += 1
            yield SPEECH, RATE
            await asyncio.sleep(0)
        if trailing_silence:
            tick += 1
            yield SILENCE, RATE

    monkeypatch.setattr(voice, "EnergyVAD", RecordingVAD)
    monkeypatch.setattr(voice, "time", SimpleNamespace(monotonic=lambda: tick, perf_counter=time.perf_counter))
    pipe = VoicePipeline(SimpleNamespace(transcribe=transcribe), None, partial_every_s=3, on_final=finals.append)
    asyncio.run(asyncio.wait_for(pipe.run(chunks()), 3))

    partials = [SPEECH * 4] if blocked else [SPEECH * n for n in (4, 7, 10)]
    final = SPEECH * 11 + (SILENCE if trailing_silence else b"")
    assert requests == [*partials, final]
    assert finals == ["speech"]
    assert snapshots == [len(pcm) for pcm in partials]
