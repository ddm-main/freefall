"""#544: push-to-talk with "Voice stays on this Mac" and no Whisper server
must name the cause within the app's 40-character error bubble."""

import asyncio
import socket

from test_voice_local import CONNECT_FAILS

from freefall.config import Config
from freefall.server.session import Session

VOICED = b"\x00\x10\x00\xf0" * 80  # 1.3 s of speech-like PCM16 at 24 kHz, not silence


def test_push_to_talk_without_local_whisper_names_the_missing_server(monkeypatch):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]  # closed again: no Whisper server listens
    monkeypatch.setenv("FREEFALL_WHISPER_LOCAL_BASE_URL", f"http://127.0.0.1:{port}/v1")

    async def run():
        session = Session(Config(stt="whisper-local", provider="fake:scripted", decider="local"))
        events = []

        async def emit(kind, **data):
            events.append((kind, data))

        session.emit = emit
        await session.listen(VOICED)
        await session.close()
        return events, session.last_error

    events, last_error = asyncio.run(run())
    assert len(events) == 1 and events[0][0] == "error" and events[0][1]["code"] == "audio"
    message = events[0][1]["message"]
    assert message == "No local Whisper server. See Settings."
    assert len(message) <= 40  # the whole hint fits the app's overlay
    assert "Cannot transcribe" not in message
    # Windows times out on a closed loopback port; macOS and Linux refuse the connection.
    assert any(f"No local Whisper server answers at 127.0.0.1:{port} ({e})" in last_error for e in CONNECT_FAILS)
