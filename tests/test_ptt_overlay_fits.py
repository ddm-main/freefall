"""#544: every push-to-talk error fits the app's 40-character overlay, whole.

The Mac overlay shows an `audio` error's message only when it fits
(CompanionNotice.limit); a longer one is replaced by "I could not hear that",
which hides the cause. So each message the brain sends for push to talk is the
whole hint in at most 40 characters, and the longer reason goes to brain.log.
"""

import asyncio
import socket

import httpx
import pytest
from test_server import HEADER, client, send, until
from test_voice_local import CONNECT_FAILS, FakeWhisper, offline  # noqa: F401  (fixture)

from freefall.audio import stt as stt_mod
from freefall.audio.local_speech import NO_RUNTIME, LocalSpeechError
from freefall.config import Config
from freefall.server import session as session_mod
from freefall.server.session import OVERLAY_CHARS, Session

VOICED = b"\x00\x10\x00\xf0" * 8000  # speech-like PCM16, not silence
LIMIT = 40  # app/Sources/FreefallCore/CompanionNotice.swift: limit


def test_overlay_limit_matches_the_app():
    swift = open("app/Sources/FreefallCore/CompanionNotice.swift").read()
    assert f"public static let limit = {LIMIT}" in swift
    assert OVERLAY_CHARS == LIMIT


def _listen(cfg, monkeypatch, stt=None, start=None, capsys=None):
    """Run Session.listen once; return the single error event and brain.log."""

    async def run():
        s = Session(cfg)
        events = []

        async def emit(kind, **data):
            events.append((kind, data))

        s.emit = emit
        if stt is not None:
            monkeypatch.setattr(session_mod, "make_stt", lambda *_a, **_k: stt)
        if start is not None:
            s.start = start
        await s.listen(VOICED)
        await s.close()
        return events, s.last_error

    events, last_error = asyncio.run(run())
    assert len(events) == 1 and events[0][0] == "error", events
    return events[0][1], last_error


class _Raises:
    def __init__(self, exc):
        self.exc = exc

    async def transcribe(self, pcm, rate):
        raise self.exc


class _Says:
    def __init__(self, text):
        self.text = text

    async def transcribe(self, pcm, rate):
        return self.text


def _closed_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_no_local_whisper_server_fits_and_logs_the_detail(offline, monkeypatch, capsys):  # noqa: F811
    port = _closed_port()
    monkeypatch.setenv("FREEFALL_WHISPER_LOCAL_BASE_URL", f"http://127.0.0.1:{port}/v1")
    err, last_error = _listen(Config(stt="whisper-local", provider="fake:scripted", decider="local"), monkeypatch)
    assert err == {"code": "audio", "message": "No local Whisper server. See Settings.", "speech_fallback": True}
    assert len(err["message"]) <= LIMIT
    # The detail is in brain.log (stderr) and last_error, not in the overlay.
    log = capsys.readouterr().err
    # Windows times out on a closed loopback port; macOS and Linux refuse the connection.
    assert any(f"No local Whisper server answers at 127.0.0.1:{port} ({e})" in log for e in CONNECT_FAILS)
    assert f"127.0.0.1:{port}" in last_error and "Settings > Voice" in last_error


@pytest.mark.parametrize(
    "fake, message",
    [
        ({"status": 503, "text": "secret-upstream-detail"}, "Local Whisper error (HTTP 503)."),
        ({"raw": b"not json"}, "Local Whisper answer unreadable."),
        ({"status": 307, "location": "http://127.0.0.1:9/elsewhere"}, "Local Whisper redirected (HTTP 307)."),
    ],
)
def test_local_whisper_failures_fit(offline, monkeypatch, fake, message):  # noqa: F811
    server = FakeWhisper(**fake)
    monkeypatch.setenv("FREEFALL_WHISPER_LOCAL_BASE_URL", server.url)
    try:
        err, _ = _listen(Config(stt="whisper-local", provider="fake:scripted", decider="local"), monkeypatch)
    finally:
        server.close()
    assert err["message"] == message and len(message) <= LIMIT
    assert "secret-upstream-detail" not in err["message"]


@pytest.mark.parametrize(
    "exc",
    [
        stt_mod.MissingSTTKey("openai:gpt-4o-mini-transcribe"),
        stt_mod.MissingSTTKey("deepseek:asr"),
        stt_mod.MissingSTTKey("gemini:gemini-3.5-flash-lite"),
        stt_mod.MissingSTTKey("some-long-vendor-name-here:model"),
        stt_mod.AudioTooLong("DeepSeek", 130.2, 120),
        LocalSpeechError(NO_RUNTIME),  # on-device model not installed: a long user message
        LocalSpeechError("x" * 200),
        httpx.ConnectError("refused"),
        httpx.ReadTimeout("slow"),
        httpx.RemoteProtocolError("broken"),
        RuntimeError("OpenAI STT HTTP 503: upstream text"),
        ValueError("anything else"),
    ],
    ids=lambda e: type(e).__name__,
)
def test_every_transcription_failure_fits(monkeypatch, capsys, exc):
    for stt in ("openai:gpt-4o-mini-transcribe", "whisper-local", "parakeet"):
        err, last_error = _listen(
            Config(stt=stt, provider="fake:scripted", decider="local"), monkeypatch, stt=_Raises(exc)
        )
        assert err["code"] == "audio"
        assert 0 < len(err["message"]) <= LIMIT, err["message"]
        assert last_error  # the reason is kept
    assert "push to talk: " in capsys.readouterr().err


def test_missing_speech_key_still_names_the_vendor(monkeypatch):
    err, last_error = _listen(
        Config(stt="deepseek:asr", provider="fake:scripted", decider="local"),
        monkeypatch,
        stt=_Raises(stt_mod.MissingSTTKey("deepseek:asr")),
    )
    assert err["message"] == "No DeepSeek speech key. See Settings."
    assert last_error.startswith("No key for DeepSeek speech to text. Add it in Settings > Models")


def test_task_start_and_stop_failures_fit(monkeypatch):
    async def boom(*_a, **_k):
        raise RuntimeError("start failed")

    cfg = Config(stt="openai:x", provider="fake:scripted", decider="local")
    err, _ = _listen(cfg, monkeypatch, stt=_Says("open the downloads folder"), start=boom)
    assert err["message"] == "Speech recognized. Task did not start." and len(err["message"]) <= LIMIT

    async def run_stop():
        s = Session(cfg)
        events = []

        async def emit(kind, **data):
            events.append((kind, data))

        real_stop = s.stop

        async def stop(*_a, **_k):
            raise RuntimeError("stop failed")

        s.emit, s.stop = emit, stop
        monkeypatch.setattr(session_mod, "make_stt", lambda *_a, **_k: _Says("stop"))
        await s.listen(VOICED)
        s.stop = real_stop
        await s.close()
        return events

    (kind, data), *_ = asyncio.run(run_stop())
    assert data["message"] == "Heard stop. Could not stop the task." and len(data["message"]) <= LIMIT


def test_no_speech_empty_busy_and_too_long_fit(monkeypatch):
    messages = []

    async def run():
        async with client() as (ws, s):
            # Silence: nothing transcribed.
            await ws.send(HEADER.pack(2, 0, 1) + b"\x00\x00" * 4000)
            await send(ws, "input.audio.end")
            messages.append((await until(ws, "error", code="audio"))["message"])
            # A tap with no audio.
            await send(ws, "input.audio.end")
            messages.append((await until(ws, "error", code="audio_empty"))["message"])
            # Past the 120 s cap.
            s.cfg.stt = "deepseek:asr"
            monkeypatch.setattr(Config, "api_key", lambda self, vendor: "test-key")
            monkeypatch.setattr(stt_mod, "client", lambda *_a, **_k: pytest.fail("audio was sent"))
            chunk = b"\x00\x10\x00\xf0" * 12000  # 1 s at 24 kHz
            for i in range(121):
                await ws.send(HEADER.pack(2, i * 1000, i + 2) + chunk)
            await send(ws, "input.audio.end")
            messages.append((await until(ws, "error", code="audio"))["message"])

    asyncio.run(run())
    assert messages[0] == "No speech heard"
    assert messages[2] == "Over 120 s. Say it in parts."
    assert all(0 < len(m) <= LIMIT for m in messages), messages
    assert len("Still transcribing, try again") <= LIMIT  # audio_busy (test_issue264_ptt)
