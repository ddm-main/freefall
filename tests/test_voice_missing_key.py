"""CLI voice never listens in silence.

`run --voice` used to start the microphone with no speech-to-text key: every
utterance failed, the failure was kept until the input ended, and a live
microphone never ends, so nothing at all was printed. Now a missing key is
refused before anything is recorded. (A failed transcription while listening
is reported by the microphone feedback in test_mic_feedback.py.)
"""

import asyncio
from types import SimpleNamespace

import pytest

from freefall import audio
from freefall.audio.stt import make_stt, missing_key
from freefall.cli import _voice_start
from freefall.config import Config

KEY_ENVS = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY", "GROQ_API_KEY", "DEEPSEEK_API_KEY")


@pytest.fixture
def no_keys(monkeypatch):
    for name in KEY_ENVS:
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize("spec", ["gemini:gemini-3.5-flash-lite", "openai:gpt-4o-mini-transcribe", "deepseek:asr"])
def test_cloud_speech_to_text_without_a_key_is_missing_one(no_keys, spec):
    assert missing_key(make_stt(spec, Config()))


def test_keyless_and_scripted_backends_never_miss_a_key(no_keys):
    assert not missing_key(make_stt("openai-compatible:whisper-1", Config()))
    assert not missing_key(make_stt("fake:fixture", Config()))
    assert not missing_key(SimpleNamespace(name="double"))  # test doubles and local engines


def test_a_set_key_is_not_missing(no_keys, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "synthetic-gemini-key-1234")
    assert not missing_key(make_stt("gemini:gemini-3.5-flash-lite", Config()))


def test_voice_without_a_key_refuses_before_recording(no_keys, monkeypatch):
    def no_microphone(*args, **kwargs):
        raise AssertionError("the microphone was opened without a speech-to-text key")

    monkeypatch.setattr(audio, "mic_chunks", no_microphone)
    args = SimpleNamespace(voice=True, voice_file=None)
    cfg = Config(stt="gemini:gemini-3.5-flash-lite")
    with pytest.raises(SystemExit) as exc:
        asyncio.run(_voice_start(args, cfg, None, SimpleNamespace(), lambda _: None))
    msg = str(exc.value)
    assert "GEMINI_API_KEY" in msg and "nothing was recorded" in msg
