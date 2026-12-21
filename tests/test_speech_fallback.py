"""Push to talk always has a path that works.

The brain's order: the configured speech-to-text, then a speech model
downloaded on this computer. When neither can transcribe, the error carries
`speech_fallback`, and the Mac app transcribes its own copy with Apple's
on-device speech (app/Sources/FreefallClient/OnDeviceSpeech.swift). Nothing is
sent anywhere on the fallback path, and a failure after the speech was
recognized never asks for it.
"""

import asyncio

import pytest
from test_ptt_overlay_fits import VOICED, _listen, _Raises, _Says

from freefall.audio import local_speech
from freefall.audio.local_speech import LocalSpeechError
from freefall.audio.stt import AudioTooLong, MissingSTTKey, SpeechOff
from freefall.config import Config
from freefall.server import session as session_mod
from freefall.server.session import Session


def _route(monkeypatch, configured, local=None, downloaded="parakeet:v3"):
    """make_stt answers `configured` for the configured spec and `local` for
    the downloaded model; returns the specs it was asked for."""
    asked = []

    def make(spec, cfg):
        asked.append(spec)
        return local if spec == downloaded else configured

    monkeypatch.setattr(session_mod, "make_stt", make)
    monkeypatch.setattr(local_speech, "downloaded", lambda exclude="": downloaded if downloaded != exclude else None)
    return asked


def _started(monkeypatch, cfg):
    said = []

    async def start(text, user=False):
        said.append(text)

    async def run():
        s = Session(cfg)
        events = []

        async def emit(kind, **data):
            events.append((kind, data))

        s.emit = emit
        s.start = start
        await s.listen(VOICED)
        await s.close()
        return events

    return said, asyncio.run(run())


@pytest.mark.parametrize(
    "exc",
    [
        MissingSTTKey("openai:gpt-4o-mini-transcribe"),
        SpeechOff(),
        LocalSpeechError("Speech model not ready.", "not downloaded"),
        OSError("connection refused"),
    ],
)
def test_a_downloaded_model_on_this_computer_answers_when_the_configured_one_cannot(monkeypatch, exc):
    asked = _route(monkeypatch, _Raises(exc), _Says("open safari"))
    said, events = _started(monkeypatch, Config(stt="openai:gpt-4o-mini-transcribe"))
    assert said == ["open safari"] and events == []
    assert asked == ["openai:gpt-4o-mini-transcribe", "parakeet:v3"]


def test_the_configured_speech_comes_first(monkeypatch):
    asked = _route(monkeypatch, _Says("open mail"), _Says("never"))
    said, _ = _started(monkeypatch, Config(stt="openai:gpt-4o-mini-transcribe"))
    assert said == ["open mail"] and asked == ["openai:gpt-4o-mini-transcribe"]


def test_too_long_is_not_retried_on_another_model(monkeypatch):
    asked = _route(monkeypatch, _Raises(AudioTooLong("DeepSeek", 130, 120)), _Says("never"))
    err, _ = _listen(Config(stt="deepseek:asr"), monkeypatch)
    assert asked == ["deepseek:asr"] and "speech_fallback" not in err


@pytest.mark.parametrize(
    "exc",
    [
        MissingSTTKey("openai:gpt-4o-mini-transcribe"),
        SpeechOff(),
        LocalSpeechError("Speech model not ready.", "not downloaded"),
        OSError("connection refused"),
    ],
)
def test_with_nothing_on_this_computer_the_app_is_told_it_may_use_its_own(monkeypatch, exc):
    _route(monkeypatch, _Raises(exc), downloaded=None)
    err, _ = _listen(Config(stt="openai:gpt-4o-mini-transcribe"), monkeypatch)
    assert err["code"] == "audio" and err["speech_fallback"] is True


def test_a_failing_downloaded_model_reports_the_configured_error(monkeypatch):
    _route(monkeypatch, _Raises(MissingSTTKey("openai:gpt-4o-mini-transcribe")), _Raises(RuntimeError("onnx")))
    err, _ = _listen(Config(stt="openai:gpt-4o-mini-transcribe"), monkeypatch)
    assert "OpenAI" in err["message"] and err["speech_fallback"] is True


def test_a_failure_after_the_speech_was_recognized_never_asks_for_a_fallback(monkeypatch):
    _route(monkeypatch, _Says("open safari"), downloaded=None)

    async def start(text, user=False):
        raise RuntimeError("planner down")

    err, _ = _listen(Config(stt="openai:gpt-4o-mini-transcribe"), monkeypatch, start=start)
    assert err["message"] == "Speech recognized. Task did not start." and "speech_fallback" not in err


def test_silence_never_asks_for_a_fallback(monkeypatch):
    _route(monkeypatch, _Raises(SpeechOff()), downloaded=None)

    async def run():
        s = Session(Config(stt="off"))
        events = []

        async def emit(kind, **data):
            events.append((kind, data))

        s.emit = emit
        await s.listen(b"\x00\x00" * 24000)
        await s.close()
        return events

    events = asyncio.run(run())
    assert events == [("error", {"code": "audio", "message": "No speech heard"})]


def test_downloaded_picks_a_ready_model_other_than_the_configured_one(monkeypatch):
    ready = {"canary:180m-flash", "whisper:small"}
    monkeypatch.setattr(local_speech, "problem", lambda spec: None if spec in ready else "not downloaded")
    assert local_speech.downloaded() == "canary:180m-flash"
    assert local_speech.downloaded(exclude="canary:180m-flash") == "whisper:small"
    monkeypatch.setattr(local_speech, "problem", lambda spec: "not downloaded")
    assert local_speech.downloaded() is None


def test_the_app_side_contract_is_in_the_protocol_doc():
    from pathlib import Path

    # docs/ is the dev repo's; the public tree's docs/ is the website.
    path = Path(__file__).resolve().parents[1] / "docs" / "PROTOCOL.md"
    if not path.is_file():
        pytest.skip("no docs/PROTOCOL.md in this tree")
    assert "speech_fallback" in path.read_text(encoding="utf-8")


# ---------------------------------------------- the app's on-device transcript


def _receive(data, pointer_before=None):
    """Feed one input.text.append to a Session; returns (started, stopped, events, pointer)."""
    import json

    started, stopped, events = [], [], []

    async def run():
        s = Session(Config(stt="openai:gpt-4o-mini-transcribe"))

        async def emit(kind, **d):
            events.append((kind, d))

        async def start(text, user=False):
            started.append((text, user))

        async def stop(*args, **_k):
            if not args:  # a stop word; close() calls stop(False) on the way out
                stopped.append(True)

        s.emit, s.start, s.stop = emit, start, stop
        s.request_pointer = pointer_before
        await s.receive(json.dumps({"type": "input.text.append", "data": data}))
        pointer = s.request_pointer
        await s.close()
        return pointer

    pointer = asyncio.run(run())
    return started, stopped, events, pointer


def test_a_spoken_transcript_from_the_app_starts_a_user_task_and_keeps_the_release_pointer():
    started, stopped, events, pointer = _receive({"text": "open safari", "spoken": True}, pointer_before=(40, 60))
    assert started == [("open safari", True)] and not stopped and not events
    assert pointer == (40, 60)  # from input.audio.end, not cleared by the text


@pytest.mark.parametrize("word", ["stop", "Stop.", "arrête"])
def test_a_spoken_stop_word_from_the_app_stops_like_the_brains_own(word):
    started, stopped, _, _ = _receive({"text": word, "spoken": True})
    assert stopped == [True] and not started


def test_a_spoken_noise_tag_from_the_app_starts_nothing():
    started, _, events, _ = _receive({"text": "[BLANK_AUDIO]", "spoken": True})
    assert not started and events == [("error", {"code": "audio", "message": "No speech heard"})]


def test_typed_text_is_unchanged_by_the_spoken_path():
    started, stopped, _, pointer = _receive({"text": "stop"}, pointer_before=(1, 2))
    assert started == [("stop", True)] and not stopped  # typed "stop" is a request, as before
    assert pointer is None


@pytest.mark.parametrize(
    "data",
    [
        {"text": "x", "spoken": "yes"},
        {"text": "x", "spoken": True, "replay": True},
        {"text": "x", "spoken": True, "routine_only": True},
    ],
)
def test_a_bad_spoken_flag_is_refused(data):
    with pytest.raises(ValueError):
        _receive(data)
