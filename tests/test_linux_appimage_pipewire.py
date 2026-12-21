"""The AppImage needs the host's libpipewire. Without it, AppRun says what to
install instead of the loader's "cannot open shared object file", and never
starts the client or a brain. Fakes stand in for the client and the Python."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="AppRun is a POSIX shell script")

ROOT = Path(__file__).resolve().parents[1]
APP_RUN = ROOT / "clients/linux/packaging/AppRun"

# The fake python: the library check passes only when TEST_PIPEWIRE is set;
# the port probe says no brain is running; starting a brain is recorded.
PYTHON = """#!/bin/sh
case "$*" in
  *ctypes*) [ -n "${TEST_PIPEWIRE:-}" ] ;;
  *freefall.cli*) touch "$TEST_DIR/brain.started" ;;
  *) exit 1 ;;
esac
"""
CLIENT = '#!/bin/sh\ntouch "$TEST_DIR/client.started"\n'


@pytest.fixture
def appdir(tmp_path):
    (tmp_path / "AppRun").write_text(APP_RUN.read_text())
    (tmp_path / "AppRun").chmod(0o755)
    for name, text in (("python/bin/python3", PYTHON), ("usr/bin/freefall-linux", CLIENT)):
        path = tmp_path / name
        path.parent.mkdir(parents=True)
        path.write_text(text)
        path.chmod(0o755)
    marker = tmp_path / "usr/share/freefall/needs-libpipewire"
    marker.parent.mkdir(parents=True)
    marker.touch()
    return tmp_path


def run(appdir, *args, os_release="", pipewire=False):
    release = appdir / "os-release"
    release.write_text(os_release)
    env = {**os.environ, "TEST_DIR": str(appdir), "FREEFALL_OS_RELEASE": str(release)}
    env.pop("TEST_PIPEWIRE", None)
    if pipewire:
        env["TEST_PIPEWIRE"] = "1"
    return subprocess.run([appdir / "AppRun", *args], env=env, capture_output=True, text=True, timeout=20)


@pytest.mark.parametrize(
    "os_release, command",
    [
        ("ID=ubuntu\nID_LIKE=debian\n", "sudo apt install libpipewire-0.3-0t64"),
        ('ID=kali\nID_LIKE="debian"\n', "sudo apt install libpipewire-0.3-0t64"),
        ("ID=fedora\n", "sudo dnf install pipewire-libs"),
        ("ID=endeavouros\nID_LIKE=arch\n", "sudo pacman -S libpipewire"),
        ('ID="opensuse-tumbleweed"\nID_LIKE="opensuse suse"\n', "sudo zypper install libpipewire-0_3-0"),
        ("ID=nixos\n", "your distribution's PipeWire library package (it provides libpipewire-0.3.so.0)"),
    ],
)
@pytest.mark.parametrize("args", [(), ("client", "--help")])
def test_missing_libpipewire_prints_the_install_command_and_starts_nothing(appdir, os_release, command, args):
    done = run(appdir, *args, os_release=os_release)
    assert done.returncode == 1
    assert "needs PipeWire's library (libpipewire-0.3.so.0)" in done.stderr
    assert f"Install it with: {command}" in done.stderr
    assert not (appdir / "client.started").exists() and not (appdir / "brain.started").exists()


def test_with_libpipewire_the_client_starts(appdir):
    done = run(appdir, "client", pipewire=True)
    assert done.returncode == 0 and (appdir / "client.started").exists()
    assert "PipeWire" not in done.stderr


def test_a_client_built_without_pipewire_is_not_checked(appdir):
    (appdir / "usr/share/freefall/needs-libpipewire").unlink()
    done = run(appdir, "client")
    assert done.returncode == 0 and (appdir / "client.started").exists()


def test_the_brain_alone_does_not_need_libpipewire(appdir):
    done = run(appdir, "brain")
    assert done.returncode == 0 and (appdir / "brain.started").exists()


def test_the_build_marks_a_pipewire_client():
    script = (ROOT / "clients/linux/packaging/build-appimage.sh").read_text()
    assert 'usr/share/freefall/needs-libpipewire"' in script
