"""Every spec name maps to the vendor whose key it reads.

A spec name with no alias in cli._key_vendor looks up a key under its own name
(say "openai-responses"), finds none, and the app refuses it with "No key"
even when the key it actually reads (OPENAI_API_KEY) is set.
"""

import asyncio

import pytest
from test_firstrun import ALL_OK, _clear_keys, _session

from freefall.cli import _key_vendor, _vendor_has_key, doctor_fixes, serve_notes
from freefall.config import DEFAULT_KEY_ENVS, Config
from freefall.decide import DECIDERS
from freefall.live import LIVE_VENDORS
from freefall.providers import VENDORS
from freefall.server.dispatch import MissingKey

# STT vendors make_stt accepts (audio/stt.py). groq has no default key env:
# its endpoint and key both come from config (base_urls, key_envs).
STT_VENDORS = {"openai", "groq", "openai-compatible", "deepseek", "gemini", "whisper-local", "fake"}
CONFIGURED_ONLY = {"groq"}


@pytest.mark.parametrize("vendor", sorted(set(VENDORS) | set(DECIDERS) | set(LIVE_VENDORS) | STT_VENDORS))
def test_every_spec_name_reads_a_known_key(vendor):
    # structured:<provider spec> reads the key of the provider it wraps.
    model = "openai-responses:gpt-5.4-mini" if vendor == "structured" else "some-model"
    key = _key_vendor(f"{vendor}:{model}")
    assert key is None or key in DEFAULT_KEY_ENVS or vendor in CONFIGURED_ONLY, (vendor, key)


def test_openai_responses_reads_the_openai_key(monkeypatch):
    _clear_keys(monkeypatch)
    spec = "openai-responses:gpt-5.4-mini"
    assert _key_vendor(spec) == "openai"
    assert not _vendor_has_key(Config(), spec)
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    assert _vendor_has_key(Config(), spec)
    notes = serve_notes(Config(provider=spec, decider="local", stt="whisper-local"))
    assert f"model {spec} uses OPENAI_API_KEY, from this environment" in notes


def test_app_runs_openai_responses_when_openai_key_is_set(monkeypatch):
    _clear_keys(monkeypatch)
    spec = "openai-responses:gpt-5.4-mini"

    async def run():
        async with _session(Config(provider=spec, decider="local"), "dry-run") as (_, s):
            with pytest.raises(MissingKey) as exc:
                s.require_key(spec)
            assert exc.value.env == "OPENAI_API_KEY"
            monkeypatch.setenv("OPENAI_API_KEY", "x")
            s.require_key(spec)  # the key it reads is set: must not raise

    asyncio.run(run())


def test_doctor_compares_the_key_vendor_with_the_app_provider(monkeypatch):
    """claude:... and the app's Anthropic need the same key: no "only for this terminal" note."""
    _clear_keys(monkeypatch)
    cfg = Config(provider="claude:claude-haiku-5-5", decider="local")
    fixes = doctor_fixes(ALL_OK, set(), {"ollama"}, cfg, app=("Anthropic", False))
    assert "needs ANTHROPIC_API_KEY, which is not set" in fixes[0]
    assert all("only for a brain you start in this terminal" not in f for f in fixes)
    # A different key in the app still gets the note.
    fixes = doctor_fixes(ALL_OK, set(), {"ollama"}, cfg, app=("OpenRouter", False))
    assert fixes[0].endswith("This is only for a brain you start in this terminal: Freefall.app uses OpenRouter.")
