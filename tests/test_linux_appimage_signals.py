"""Signals sent to AppRun stop the processes it owns, without a real desktop or brain."""

import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the AppImage launcher runs on Linux")

APP_RUN = Path(__file__).resolve().parents[1] / "clients/linux/packaging/AppRun"
CHILD = """\
import os
import signal
import sys
from pathlib import Path

state = Path(os.environ["TEST_APPDIR"])
role = sys.argv[1]
if role == "probe":
    sys.exit(0 if (state / "brain.ready").exists() and not os.environ.get("TEST_STARTUP") else 1)

def stop(*_):
    (state / f"{role}.stopped").touch()
    sys.exit(0)

signal.signal(signal.SIGTERM, stop)
(state / f"{role}.pid").write_text(str(os.getpid()))
(state / f"{role}.token").write_text(os.environ.get("FREEFALL_OWNER_TOKEN", ""))
(state / f"{role}.ready").touch()
if role == "client" and os.environ.get("TEST_EXIT"):
    (state / "client.input").write_text(sys.stdin.read())
    sys.exit(int(os.environ["TEST_EXIT"]))
signal.pause()
"""


@pytest.fixture
def appdir(tmp_path):
    shutil.copy2(APP_RUN, tmp_path / "AppRun")
    (tmp_path / "child.py").write_text(CHILD)
    command = f"exec {shlex.quote(sys.executable)} {shlex.quote(str(tmp_path / 'child.py'))}"
    # The Python stand-in: the brain, a fixed owner token, or the port probe.
    brain_case = f"*freefall.cli*) {command} brain ;;"
    token_case = f"*secrets*) echo {'0' * 64} ;;"
    python = f'case "$*" in {brain_case} {token_case} *) {command} probe ;; esac'
    for name, script in (
        ("python/bin/python3", python),
        ("usr/bin/freefall-linux", f'{command} client "$@"'),
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True)
        path.write_text(f"#!/bin/sh\n{script}\n")
        path.chmod(0o755)
    return tmp_path


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
@pytest.mark.parametrize("startup", [False, True])
def test_apprun_stops_its_children_on_signal(appdir, signum, startup):
    env = {**os.environ, "TEST_APPDIR": str(appdir)}
    if startup:
        env["TEST_STARTUP"] = "1"
    process = subprocess.Popen([appdir / "AppRun"], env=env, start_new_session=True)
    try:
        ready = appdir / ("brain.ready" if startup else "client.ready")
        deadline = time.monotonic() + 5
        while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ready.exists()
        process.send_signal(signum)
        assert process.wait(timeout=5) == 128 + signum
        assert (appdir / "brain.stopped").exists()
        assert (appdir / "client.stopped").exists() == (not startup)
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=5)


def test_apprun_preserves_client_input_and_exit_status(appdir):
    result = subprocess.run(
        [appdir / "AppRun"],
        env={**os.environ, "TEST_APPDIR": str(appdir), "TEST_EXIT": "23"},
        input="synthetic prompt\n",
        text=True,
        timeout=5,
    )
    assert result.returncode == 23
    assert (appdir / "client.input").read_text() == "synthetic prompt\n"
    assert (appdir / "brain.stopped").exists()


def test_apprun_gives_the_brain_it_starts_and_the_client_one_owner_token(appdir):
    result = subprocess.run(
        [appdir / "AppRun"],
        env={**os.environ, "TEST_APPDIR": str(appdir), "TEST_EXIT": "0", "FREEFALL_OWNER_TOKEN": "stale" * 8},
        stdin=subprocess.DEVNULL,
        timeout=5,
    )
    assert result.returncode == 0
    token = (appdir / "brain.token").read_text()
    assert token == "0" * 64, "a fresh token, never one from the environment"
    assert (appdir / "client.token").read_text() == token


def test_apprun_attaches_to_a_running_brain_by_exec(appdir):
    (appdir / "brain.ready").touch()  # the probe now sees a brain listening
    result = subprocess.Popen(
        [appdir / "AppRun"],
        env={**os.environ, "TEST_APPDIR": str(appdir), "TEST_EXIT": "0", "FREEFALL_OWNER_TOKEN": "stale" * 8},
        stdin=subprocess.DEVNULL,
    )
    assert result.wait(timeout=5) == 0
    assert (appdir / "client.pid").read_text() == str(result.pid)
    assert not (appdir / "brain.pid").exists()
    # A brain this script did not start gets no token: the client says it is not verified.
    assert (appdir / "client.token").read_text() == ""


def test_apprun_stops_nothing_by_name_or_port():
    code = "\n".join(line.split("#", 1)[0] for line in APP_RUN.read_text().splitlines())
    assert not re.search(r"\b(pkill|killall|pgrep|pidof|fuser|lsof|ss|netstat)\b", code)
    kills = re.findall(r"\bkill\b[^;|&\n]*", code)
    assert kills  # every kill names a process ID this script saved
    for call in kills:
        assert re.fullmatch(r'kill (-0 )?"\$(pid|BRAIN)" 2>/dev/null ?', call), call
