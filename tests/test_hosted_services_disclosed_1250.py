"""public #1250: every hosted service the brain sends to is disclosed.

A brain started by hand, with a hosted planner and an OpenAI key in its
shell, uses OpenAI for the safety check and speech-to-text. The app named
only its own settings, so it never said OpenAI. Now:

- session.created reports the speech-to-text spec next to the planner and
  the safety check, so the app (and the Windows and Linux clients) can name
  every company the brain sends screen, text or audio to;
- `serve --only-named-hosted` (the Windows client's bundled brain, which
  keeps the shell's keys) uses a hosted safety check or speech-to-text only
  when the user named one;
- a brain the app started says "paste it in Settings > Models" for a missing
  key: a variable never reaches it.
"""

import asyncio
import json
import os
from pathlib import Path

import pytest

from freefall import cli
from freefall import config as config_mod
from freefall import server as server_mod
from freefall.config import Config
from freefall.server.dispatch import MissingKey

HOSTED_DECIDER = Config().decider
HOSTED_STT = Config().stt
PLANNER = "anthropic:claude-sonnet-5"


@pytest.fixture
def env(monkeypatch, tmp_path):
    """No user config, no FREEFALL_/FREEFALL_ variables; OpenAI and Anthropic keys set."""
    for name in list(os.environ):
        if name.startswith(("FREEFALL_", "FREEFALL_")):
            monkeypatch.delenv(name)
    monkeypatch.setattr(config_mod, "CONFIG_PATHS", [tmp_path / "none.toml"])
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-real")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-not-real")
    return monkeypatch


def serve_config(env, *argv):
    """The Config `freefall serve ARGV` would listen with (the server is not started)."""
    seen = {}

    async def fake_serve(host, port, cfg):
        seen["cfg"] = cfg

    env.setattr(server_mod, "serve", fake_serve)
    args = cli.build_parser().parse_args(["serve", "--provider", PLANNER, *argv])
    assert args.func(args) in (None, 0)
    return seen["cfg"]


def test_the_premise_a_key_in_the_shell_picks_openai(env):
    cfg = serve_config(env)
    assert (cfg.decider, cfg.stt) == (HOSTED_DECIDER, HOSTED_STT)
    assert HOSTED_DECIDER.startswith("openai:") and HOSTED_STT.startswith("openai:")


def test_only_named_hosted_keeps_unnamed_jobs_on_this_computer(env, capsys):
    cfg = serve_config(env, "--only-named-hosted")
    assert (cfg.provider, cfg.decider, cfg.stt) == (PLANNER, "local", "off")
    out = capsys.readouterr().out
    assert (
        f"note: this brain sends data only to hosted services you named, so the safety check uses the offline 'local' checker instead of {HOSTED_DECIDER}"
        in out
    )
    assert f"push to talk does not send your voice to {HOSTED_STT}" in out
    assert "Settings > Voice" not in out  # the Windows client has no Settings window


def test_only_named_hosted_keeps_what_the_user_named(env):
    env.setenv("FREEFALL_DECIDER", "structured:anthropic:claude-haiku-5")
    cfg = serve_config(env, "--only-named-hosted", "--stt", HOSTED_STT)
    assert (cfg.decider, cfg.stt) == ("structured:anthropic:claude-haiku-5", HOSTED_STT)
    assert cfg.kept_local == []


def test_only_named_hosted_keeps_the_config_files_choice(env, tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(f'decider = "{HOSTED_DECIDER}"\n')
    env.setattr(config_mod, "CONFIG_PATHS", [path])
    cfg = serve_config(env, "--only-named-hosted")
    assert (cfg.decider, cfg.stt) == (HOSTED_DECIDER, "off")


def test_the_apps_brain_without_an_openai_key_reports_no_openai_job(env, capsys):
    # The default app setup: a hosted planner that is not OpenAI, its key from
    # the Keychain, no OpenAI key saved. Nothing may name OpenAI, or the saved
    # consent would never cover what session.created reports.
    env.delenv("OPENAI_API_KEY")
    env.delenv("ANTHROPIC_API_KEY")
    env.setenv("OPENROUTER_API_KEY", "sk-or-test-not-real")
    env.setenv("FREEFALL_APP_KEYS", "OPENROUTER_API_KEY")
    seen = {}

    async def fake_serve(host, port, cfg):
        seen["cfg"] = cfg

    env.setattr(server_mod, "serve", fake_serve)
    args = cli.build_parser().parse_args(["serve", "--provider", "openrouter:google/gemini-3.1-flash-lite"])
    args.func(args)
    cfg = seen["cfg"]
    assert (cfg.decider, cfg.stt) == ("local", "off")
    assert f"note: speech-to-text {HOSTED_STT} has no key, so push to talk is off" in capsys.readouterr().out


def test_speech_to_text_turned_off_stays_off_with_a_deepseek_planner(env):
    # "off" needs no key: it must not become deepseek:asr, DeepSeek's
    # stand-in for a speech-to-text without a key.
    env.setenv("DEEPSEEK_API_KEY", "sk-ds-test-not-real")
    assert cli._key_vendor("off") is None
    seen = {}

    async def fake_serve(host, port, cfg):
        seen["cfg"] = cfg

    env.setattr(server_mod, "serve", fake_serve)
    args = cli.build_parser().parse_args(["serve", "--provider", "deepseek:deepseek-v4", "--only-named-hosted"])
    args.func(args)
    assert seen["cfg"].stt == "off"
    # Without the flag, a missing OpenAI key still gives DeepSeek's own speech-to-text.
    env.delenv("OPENAI_API_KEY")
    args = cli.build_parser().parse_args(["serve", "--provider", "deepseek:deepseek-v4"])
    args.func(args)
    assert seen["cfg"].stt == "deepseek:asr"


def test_the_linux_appimage_starts_its_brain_with_only_named_hosted():
    app_run = (Path(__file__).resolve().parents[1] / "clients/linux/packaging/AppRun").read_text()
    code = [ln.strip() for ln in app_run.splitlines() if not ln.strip().startswith("#")]
    assert "( brain --only-named-hosted ) &" in code
    assert 'brain) shift; brain "$@" ;;' in code  # `Freefall.AppImage brain` by hand: unchanged


def test_session_created_reports_speech_to_text():
    from jsonschema import Draft202012Validator

    from freefall.server.session import Session

    spec = json.loads((Path(__file__).resolve().parents[1] / "protocol" / "freefall-protocol.v1.json").read_text())

    class WS:
        def __init__(self):
            self.sent = []

        async def send(self, msg):
            self.sent.append(json.loads(msg))

    async def created():
        ws = WS()
        cfg = Config(provider="fake:demo", decider=HOSTED_DECIDER, stt=HOSTED_STT)
        await Session(cfg, ws=ws).create({"mode": "dry-run", "modes": ["dry-run"]})
        return next(e for e in ws.sent if e["type"] == "session.created")

    ev = asyncio.run(created())
    assert ev["data"]["decider"] == HOSTED_DECIDER
    assert ev["data"]["stt"] == HOSTED_STT
    assert ev["data"]["voice_local"] is False
    assert not list(Draft202012Validator(spec).iter_errors(ev)), ev


def test_missing_key_points_the_apps_brain_at_settings(monkeypatch):
    monkeypatch.delenv("FREEFALL_APP_KEYS", raising=False)
    by_hand = str(MissingKey("anthropic", "ANTHROPIC_API_KEY"))
    assert by_hand == "No key for Anthropic. Add it in Settings > Models, or export ANTHROPIC_API_KEY=<your key>."
    monkeypatch.setenv("FREEFALL_APP_KEYS", "")  # the app started this brain, with no key saved
    from_app = str(MissingKey("anthropic", "ANTHROPIC_API_KEY"))
    assert from_app == "No key for Anthropic. Paste it in Settings > Models."
    assert "ANTHROPIC_API_KEY" not in from_app
