"""A config path that is not a regular file is refused, not read.

`--config /dev/zero` pulled the device into memory until the process died with
a MemoryError, and a FIFO blocked until a writer appeared. Neither is a config
file, and a runaway file is not one either.
"""

import os
import sys

import pytest

from freefall.config import MAX_CONFIG_BYTES, ConfigError, load_config


def test_a_directory_is_refused(tmp_path):
    with pytest.raises(ConfigError, match="not a regular file"):
        load_config(tmp_path)


@pytest.mark.skipif(sys.platform == "win32", reason="no character devices or FIFOs")
def test_a_character_device_is_refused_instead_of_being_read():
    with pytest.raises(ConfigError, match="not a regular file"):
        load_config("/dev/zero")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX FIFOs")
def test_a_fifo_is_refused_instead_of_blocking(tmp_path):
    fifo = tmp_path / "config.fifo"
    os.mkfifo(fifo)
    with pytest.raises(ConfigError, match="not a regular file"):
        load_config(fifo)


def test_a_runaway_file_is_refused(tmp_path):
    big = tmp_path / "freefall.toml"
    big.write_text("fps = 4\n" + "#" * (MAX_CONFIG_BYTES + 1))
    with pytest.raises(ConfigError, match="larger than"):
        load_config(big)


def test_a_regular_config_file_still_loads(tmp_path):
    path = tmp_path / "freefall.toml"
    path.write_text("fps = 4\n")
    assert load_config(path).fps == 4.0


def test_the_default_paths_still_skip_what_is_not_a_file(tmp_path, monkeypatch):
    # ~/.config/freefall/config.toml as a directory is ignored, not an error:
    # only an explicit --config is refused.
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".config" / "freefall" / "config.toml").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    assert load_config().fps == 4.0


def test_a_missing_config_still_says_it_does_not_exist(tmp_path):
    with pytest.raises(ConfigError, match="No such file"):
        load_config(tmp_path / "missing.toml")
