import pytest

from freefall.config import ConfigError, load_config


@pytest.mark.parametrize(
    "setting", ['keys = "dummy"', "[keys]\nopenai = false", 'base_urls = ["dummy"]', "[base_urls]\nopenai = 42"]
)
def test_invalid_provider_maps_fail_at_config_load(tmp_path, setting):
    path = tmp_path / "freefall.toml"
    path.write_text(setting + "\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="keys|base_urls"):
        load_config(path)
