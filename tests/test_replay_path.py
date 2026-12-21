"""A run log path that is not a regular file is refused, not read forever.

`freefall replay /dev/zero` pulled the device into memory until the process
died with a MemoryError: the reader opened whatever it was given.
"""

import os
import sys

import pytest

from freefall.cli import main
from freefall.telemetry import RunRecordError, iter_run


@pytest.mark.skipif(sys.platform == "win32", reason="no character devices or FIFOs")
def test_replay_refuses_a_character_device(capsys):
    assert main(["replay", "/dev/zero"]) == 1
    err = capsys.readouterr().err
    assert "not a regular file" in err
    assert "Traceback" not in err


@pytest.mark.skipif(sys.platform == "win32", reason="no character devices or FIFOs")
def test_the_reader_refuses_a_character_device():
    with pytest.raises(RunRecordError, match="not a regular file"):
        list(iter_run("/dev/zero"))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX FIFOs")
def test_the_reader_refuses_a_fifo_instead_of_blocking(tmp_path):
    fifo = tmp_path / "run.fifo"
    os.mkfifo(fifo)
    with pytest.raises(RunRecordError, match="not a regular file"):
        list(iter_run(fifo))


def test_a_real_run_log_still_replays(tmp_path, capsys):
    log = tmp_path / "run.jsonl"
    log.write_text('{"t": 0.0, "type": "line", "text": "click 1 2"}\n')
    assert main(["replay", str(log)]) == 0
    assert "replay" in capsys.readouterr().out


def test_a_missing_run_log_still_says_it_does_not_exist(tmp_path, capsys):
    assert main(["replay", str(tmp_path / "missing.jsonl")]) == 1
    err = capsys.readouterr().err
    assert "No such file" in err
    assert "not a regular file" not in err
