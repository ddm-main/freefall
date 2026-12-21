"""A provider or decider spec that names nothing is a config error, not a crash.

`--provider openrouter:` (no model), `--provider nonsense`, and the same strings
in the config, used to end in a ValueError traceback: the registries raised a
plain ValueError and only ConfigError is reported as `error: ...`.
"""

import pytest

from freefall.cli import main
from freefall.config import ConfigError
from freefall.decide import get_decider
from freefall.providers import get_provider


@pytest.mark.parametrize("spec", ["nonsense", ":", ":gpt", "open router:gpt"])
def test_an_unknown_provider_vendor_is_a_config_error(spec):
    with pytest.raises(ConfigError, match="unknown provider vendor"):
        get_provider(spec)


def test_a_provider_spec_without_a_model_is_a_config_error():
    with pytest.raises(ConfigError, match="needs a model"):
        get_provider("openrouter:")


def test_an_unknown_decider_is_a_config_error():
    with pytest.raises(ConfigError, match="unknown decider"):
        get_decider("nope")


def test_a_usable_spec_still_builds():
    assert get_provider("fake:demo").name == "fake:demo"
    assert get_decider("local").name == "local"


def test_the_run_command_reports_a_bad_provider_without_a_traceback(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path / "data"))
    rc = main(["run", "--text", "hi", "--provider", "openrouter:"])
    err = capsys.readouterr().err
    assert rc == 2
    assert "error:" in err
    assert "needs a model" in err
    assert "Traceback" not in err
