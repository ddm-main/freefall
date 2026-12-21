"""public #1276: OLLAMA_API_KEY reaches the `ollama` vendor.

The OpenAI-compatible provider sends `Authorization: Bearer <key>` when it
has a key, but `ollama` had no key variable of its own, so an Ollama server
or gateway that asks for a Bearer key answered 401. OLLAMA_API_KEY is read
now, and only it: a key meant for another OpenAI-compatible server
(OPENAI_COMPATIBLE_API_KEY) never goes to Ollama's address. More tests from
public #1283 and #1285 are in test_providers.py, test_doctor_local_servers.py
and test_redact.py.
"""

import pytest

from freefall import providers
from freefall.config import Config
from freefall.redact import redact

KEYS = ("OLLAMA_API_KEY", "OPENAI_COMPATIBLE_API_KEY")


@pytest.fixture
def env(monkeypatch):
    for name in KEYS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def ollama(spec="ollama:qwen2.5vl:7b"):
    return providers.get_provider(spec, Config())


def test_ollama_api_key_is_sent_as_bearer(env):
    env.setenv("OLLAMA_API_KEY", "ollama-test-key-not-real")
    p = ollama()
    assert p.headers()["authorization"] == "Bearer ollama-test-key-not-real"
    assert Config().api_key_source("ollama") == "OLLAMA_API_KEY"


def test_a_key_for_another_server_never_goes_to_ollama(env):
    env.setenv("OPENAI_COMPATIBLE_API_KEY", "generic-test-key-not-real")
    assert "authorization" not in ollama().headers()
    assert Config().api_key_source("ollama") is None


def test_stock_ollama_sends_no_key(env):
    assert "authorization" not in ollama().headers()


def test_ollamas_key_goes_to_ollama_only(env):
    env.setenv("OLLAMA_API_KEY", "ollama-test-key-not-real")
    for spec in ("lmstudio:m", "vllm:m"):
        assert "authorization" not in providers.get_provider(spec, Config()).headers(), spec


def test_ollama_still_needs_no_key_and_errors_hide_it(env):
    from freefall.cli import _key_vendor

    assert _key_vendor("ollama:qwen2.5vl:7b") is None  # never "No key for ollama"
    env.setenv("OLLAMA_API_KEY", "ollama-test-key-not-real")
    assert "ollama-test-key-not-real" not in redact("401 from gateway, key ollama-test-key-not-real refused")
