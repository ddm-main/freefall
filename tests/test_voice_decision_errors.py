"""A failed decision after successful transcription is different from a negative answer."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from freefall import audio, cli
from freefall.brain import RunResult
from freefall.config import Config
from freefall.decide import Answer

from test_voice_local import _fake_capture


def answer(probability):
    return [Answer("addressed_to_agent", "predicate", probability=probability)]


def run_file(tmp_path, monkeypatch, *decisions):
    _fake_capture(monkeypatch)
    path = tmp_path / "request.wav"
    # 300 ms of voiced PCM and enough silence for the VAD to close each utterance.
    speech = b"\x00\x20" * 4800 + bytes(19200)
    audio.write_wav(path, speech * len(decisions) or bytes(19200), 16_000)
    chunks = audio.wav_chunks
    monkeypatch.setattr(audio, "wav_chunks", lambda path, realtime: chunks(path, realtime=False))
    decide = AsyncMock(side_effect=decisions)
    monkeypatch.setattr("freefall.decide.get_decider", lambda *args: SimpleNamespace(decide=decide))
    monkeypatch.setattr("freefall.tasks.TaskStore", Mock())
    monkeypatch.setattr("freefall.telemetry.Telemetry", Mock())
    run = AsyncMock(return_value=RunResult(status="done"))
    monkeypatch.setattr("freefall.brain.Brain.run", run)
    cfg = Config(
        provider="fake:demo",
        decider="fake",
        stt="fake:private-transcript",
        data_dir=str(tmp_path),
        runs_dir=str(tmp_path / "runs"),
    )
    args = cli.build_parser().parse_args(["run", "--voice-file", str(path), "--no-tap"])
    code = asyncio.run(cli._run_async(args, cfg))
    assert decide.await_count == len(decisions)
    return code, run


@pytest.mark.parametrize(
    "decisions",
    [(RuntimeError("private-provider-detail"),), ([],), (answer(None),), (TimeoutError(), answer(0.0))],
    ids=["exception", "empty", "unscored", "followed-by-background-speech"],
)
def test_failed_decision_is_reported_without_speech_or_provider_details(tmp_path, monkeypatch, capsys, decisions):
    code, run = run_file(tmp_path, monkeypatch, *decisions)
    out = capsys.readouterr().out
    assert code == 3, out
    run.assert_not_awaited()
    assert "voice decision failed" in out and "--decider" in out
    assert "no utterance addressed" not in out and "speech-to-text failed" not in out
    assert "task:" not in out and "private-transcript" not in out and "private-provider-detail" not in out


@pytest.mark.parametrize("decisions", [(), (answer(0.0),)])
def test_silence_and_background_speech_are_still_no_request(tmp_path, monkeypatch, capsys, decisions):
    code, run = run_file(tmp_path, monkeypatch, *decisions)
    out = capsys.readouterr().out
    assert code == 1, out
    run.assert_not_awaited()
    assert "no utterance addressed" in out and "voice decision failed" not in out


def test_later_addressed_speech_can_still_start_a_task(tmp_path, monkeypatch, capsys):
    transcribe = AsyncMock(side_effect=["private-transcript", "next request"])
    monkeypatch.setattr(audio, "make_stt", lambda *args: SimpleNamespace(name="fake", transcribe=transcribe))
    code, run = run_file(tmp_path, monkeypatch, TimeoutError(), answer(1.0))
    out = capsys.readouterr().out
    assert code == 0, out
    run.assert_awaited_once_with("next request")
    assert "voice decision failed" not in out and "private-transcript" not in out
