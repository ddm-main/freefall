"""A status probe that runs past its deadline is stopped, also where os.killpg does not exist (Windows)."""

from __future__ import annotations

import os
import subprocess
import sys
import time

from freefall import accounts


def _sleeper(tmp_path, timeout=0.1):
    start = time.monotonic()
    result = accounts.run_status(
        [sys.executable, "-c", "import time; time.sleep(10)"], dict(os.environ), str(tmp_path), timeout=timeout
    )
    return result, time.monotonic() - start


def test_run_status_stops_a_timed_out_child(tmp_path):
    result, elapsed = _sleeper(tmp_path)
    assert result is None
    assert elapsed < 5.0


def test_run_status_falls_back_to_kill_without_killpg(tmp_path, monkeypatch):
    monkeypatch.delattr(os, "killpg", raising=False)
    result, elapsed = _sleeper(tmp_path)
    assert result is None
    assert elapsed < 5.0


def test_run_status_kills_the_process_when_killpg_is_missing(monkeypatch):
    killed = []

    class FakeProc:
        pid = 12345
        returncode = 1

        def communicate(self, timeout=None):
            if not killed:
                raise subprocess.TimeoutExpired("probe", timeout)
            return b"", None

        def kill(self):
            killed.append(True)

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: FakeProc())
    monkeypatch.delattr(accounts.os, "killpg", raising=False)
    assert accounts.run_status(["probe"], {}, ".") is None
    assert killed == [True]
