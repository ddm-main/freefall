"""#544: a model with no key fails every request. The app and doctor must say so plainly.

Typed and spoken requests get error `missing_key` with "No key for <provider>." in the
first 40 characters the Mac overlay shows; doctor reports it as FAIL and as a fix, for
the terminal's model and for the model picked in Freefall.app.
"""

import asyncio
import json
from types import SimpleNamespace

import pytest
from test_firstrun import ALL_OK, _clear_keys, _send, _session

from freefall.audio.stt import make_stt, missing_key
from freefall.cli import _voice_start, doctor_fixes, selected_key_report
from freefall.config import Config

SPEECH = b"\x00\x10\x00\xf0" * 80


async def _next_error(ws):
    async with asyncio.timeout(5):
        while True:
            ev = json.loads(await ws.recv())
            assert ev["type"] != "task.updated", ev  # refused before any task exists
            if ev["type"] == "error":
                return ev["data"]


def test_typed_request_without_key_says_no_key_for_the_provider(monkeypatch):
    _clear_keys(monkeypatch)

    async def run():
        async with _session(Config(provider="openrouter:google/gemini-3.1-flash-lite", decider="local"), "dry-run") as (
            ws,
            s,
        ):
            await _send(ws, "input.text.append", text="open the Downloads folder in Finder")
            err = await _next_error(ws)
            assert err["code"] == "missing_key"
            assert err["message"][:40] == "No key for OpenRouter. Add it in Setting"
            assert "OPENROUTER_API_KEY" in err["message"]
            assert s.job is None and s.tasks.list() == []

    asyncio.run(run())


def test_spoken_request_without_key_says_no_key_not_speech_failure(monkeypatch):
    """Speech was recognized; only the model's key is missing. Do not blame speech."""
    _clear_keys(monkeypatch)

    async def run():
        cfg = Config(provider="anthropic:claude-haiku-5-5", decider="local", stt="fake:open the Downloads folder")
        async with _session(cfg, "dry-run") as (ws, s):
            await s.listen(SPEECH)
            err = await _next_error(ws)
            assert err == {
                "code": "missing_key",
                "message": "No key for Anthropic. Add it in Settings > Models, or export ANTHROPIC_API_KEY=<your key>.",
            }
            assert s.job is None

    asyncio.run(run())


@pytest.mark.parametrize(
    ("platform", "message"),
    [
        (
            "windows",
            "No key for OpenRouter. Run setx OPENROUTER_API_KEY <your key> in a terminal, then start Freefall again.",
        ),
        (
            "linux",
            "No key for OpenRouter. Run export OPENROUTER_API_KEY=<your key>, then start Freefall from that terminal.",
        ),
        ("macos", "No key for OpenRouter. Add it in Settings > Models, or export OPENROUTER_API_KEY=<your key>."),
    ],
)
def test_the_missing_key_fix_fits_the_clients_platform(monkeypatch, platform, message):
    """Windows and Linux clients have no Settings > Models: name the command that sets the key there."""
    _clear_keys(monkeypatch)

    async def run():
        cfg = Config(provider="openrouter:google/gemini-3.1-flash-lite", decider="local")
        async with _session(cfg, "dry-run") as (ws, s):
            s.platform = platform  # as session.create sets it for that client
            await _send(ws, "input.text.append", text="write a short reply to this email")
            err = await _next_error(ws)
            assert err == {"code": "missing_key", "message": message}
            assert err["message"].startswith("No key for OpenRouter.")  # the overlay's first words

    asyncio.run(run())


def test_keyless_local_model_is_not_refused(monkeypatch):
    _clear_keys(monkeypatch)

    async def run():
        async with _session(Config(provider="ollama:gemma4:e4b", decider="local"), "dry-run") as (_, s):
            s.require_key("ollama:gemma4:e4b")  # Local (Ollama) needs no key: must not raise

    asyncio.run(run())


def test_doctor_marks_the_selected_model_without_key_as_fail(monkeypatch):
    _clear_keys(monkeypatch)
    cfg = Config(provider="openrouter:google/gemini-3.1-flash-lite", decider="local")
    lines = selected_key_report(cfg, None, None)
    assert lines[0].startswith("Selected model: openrouter:google/gemini-3.1-flash-lite. FAIL:")
    assert "OPENROUTER_API_KEY is NOT set" in lines[0]
    fixes = doctor_fixes(ALL_OK, set(), {"ollama"}, cfg)
    assert len(fixes) == 1 and "needs OPENROUTER_API_KEY, which is not set" in fixes[0]


def test_doctor_says_the_terminal_fix_does_not_apply_to_the_app(monkeypatch):
    """The reporter's case: the terminal default is OpenRouter, the app uses Local."""
    _clear_keys(monkeypatch)
    cfg = Config(provider="openrouter:google/gemini-3.1-flash-lite", decider="local")
    fixes = doctor_fixes(ALL_OK, set(), {"ollama"}, cfg, app=("Local", None))
    assert len(fixes) == 1
    assert fixes[0].endswith("This is only for a brain you start in this terminal: Freefall.app uses Local.")
    # Same provider in the app and here: the fix applies to both, no note.
    fixes = doctor_fixes(ALL_OK, set(), {"ollama"}, cfg, app=("OpenRouter", False))
    assert "only for a brain you start in this terminal" not in fixes[0]


def test_doctor_fails_when_the_app_model_has_no_saved_key(monkeypatch):
    """A key in this terminal must not hide that the app's own model has none: never "All good"."""
    _clear_keys(monkeypatch)
    monkeypatch.setenv("OPENROUTER_API_KEY", "x")
    cfg = Config(provider="openrouter:x/y", decider="local")
    assert doctor_fixes(ALL_OK, {"openrouter"}, set(), cfg, app=("Anthropic", True)) == []
    fixes = doctor_fixes(ALL_OK, {"openrouter"}, set(), cfg, app=("Anthropic", False))
    assert len(fixes) == 1
    assert "Freefall.app uses Anthropic, which needs ANTHROPIC_API_KEY, but none is saved" in fixes[0]
    assert "pick Local" in fixes[0]
    line = selected_key_report(cfg, "Anthropic", False)[1]
    assert line.startswith("FAIL: Freefall.app uses Anthropic")
    # Keyless app models are never a fix.
    assert doctor_fixes(ALL_OK, {"openrouter"}, set(), cfg, app=("Local", None)) == []


def test_every_no_key_message_starts_the_same_way(monkeypatch):
    """Planner key (app), speech key (app) and speech key (run --voice): one wording, "No key for ..."."""
    _clear_keys(monkeypatch)

    async def app_voice():
        cfg = Config(provider="fake:demo", decider="local", stt="openai:gpt-4o-mini-transcribe")
        async with _session(cfg, "dry-run") as (ws, s):
            await s.listen(SPEECH)
            return (await _next_error(ws))["message"]

    voice = asyncio.run(app_voice())
    assert voice == "No key for OpenAI speech. See Settings."  # fits the overlay (40)
    with pytest.raises(SystemExit) as exc:
        cfg = Config(stt="openai:gpt-4o-mini-transcribe")
        asyncio.run(_voice_start(SimpleNamespace(voice=True, voice_file=None), cfg, None, None, print))
    assert str(exc.value).startswith(
        "No key for speech to text openai:gpt-4o-mini-transcribe, so nothing was recorded."
    )


def test_run_voice_with_a_local_whisper_server_is_not_refused(monkeypatch):
    """whisper-local takes no key: the #571 preflight must not stop it (one check with transcribe())."""
    _clear_keys(monkeypatch)
    assert not missing_key(make_stt("whisper-local", Config()))
    assert missing_key(make_stt("openai:gpt-4o-mini-transcribe", Config()))
