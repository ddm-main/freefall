"""Source builds keep macOS permissions across rebuilds (public #831).

`make app` signs with a stable identity: the local one when this Mac already
has it, else the only Apple Development identity, else a new self-signed one
in its own keychain. The DMG for other Macs never uses a local identity. The
choice runs on canned `security find-identity` output; nothing here touches a
real keychain or builds the app."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BUNDLE = ROOT / "app" / "scripts" / "bundle.sh"
if not BUNDLE.exists():
    pytest.skip("app/ not present", allow_module_level=True)
if not shutil.which("sh"):
    pytest.skip("needs sh", allow_module_level=True)

DEV = '  1) 0123456789ABCDEF0123456789ABCDEF01234567 "Apple Development: Ada Lovelace (TEAM123456)"'
DEV2 = '  2) 89ABCDEF0123456789ABCDEF0123456789ABCDEF "Apple Development: Grace Hopper (TEAM654321)"'
DEVID = '  1) FEDCBA9876543210FEDCBA9876543210FEDCBA98 "Developer ID Application: Ada Lovelace (TEAM123456)"'
LOCAL = '  1) 1111111111111111111111111111111111111111 "Freefall Local Signing"'
FOOTER = "     {n} valid identities found"


def sign_choice(listing: str, local_exists: bool, tmp_path: Path) -> str:
    text = BUNDLE.read_text(encoding="utf-8")
    fn = re.search(r"^sign_choice\(\) \{\n.*?^\}\n", text, re.M | re.S).group(0)
    script = fn + 'sign_choice "$1"\n'
    out = subprocess.run(
        ["sh", "-c", script, "sh", "1" if local_exists else "0"],
        input=listing,
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin"},
        check=True,
    )
    return out.stdout.strip()


def listing(*lines: str) -> str:
    return "\n".join([*lines, FOOTER.format(n=len(lines))]) + "\n"


@pytest.mark.parametrize(
    "lines, local_exists, expected",
    [
        ((), False, "local"),
        ((DEV,), False, "dev 0123456789ABCDEF0123456789ABCDEF01234567 Apple Development: Ada Lovelace (TEAM123456)"),
        ((DEV, DEV2), False, "local"),  # two: no guessing which one is the user's
        ((DEVID,), False, "local"),  # a Developer ID is for releases (FREEFALL_SIGN_ID), never picked by itself
        (
            (DEVID, DEV),
            False,
            "dev 0123456789ABCDEF0123456789ABCDEF01234567 Apple Development: Ada Lovelace (TEAM123456)",
        ),
        ((DEV,), True, "local"),  # this Mac's grants are tied to the local identity already: keep it
        ((LOCAL,), True, "local"),
    ],
)
def test_the_stable_identity_choice(tmp_path, lines, local_exists, expected):
    assert sign_choice(listing(*lines), local_exists, tmp_path) == expected


def test_an_identity_name_is_never_run_as_shell(tmp_path):
    odd = '  1) 0123456789ABCDEF0123456789ABCDEF01234567 "Apple Development: x $(touch pwned) `touch pwned2` (T)"'
    out = sign_choice(listing(odd), False, tmp_path)
    assert out == "dev 0123456789ABCDEF0123456789ABCDEF01234567 Apple Development: x $(touch pwned) `touch pwned2` (T)"
    assert not (tmp_path / "pwned").exists() and not (tmp_path / "pwned2").exists()


def test_a_bad_signing_mode_is_refused_before_anything_runs(tmp_path):
    fake = tmp_path / "security"
    fake.write_text('#!/bin/sh\ntouch "$0.ran"\n', encoding="utf-8")
    fake.chmod(0o755)
    done = subprocess.run(
        ["sh", str(BUNDLE)],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", "HOME": str(tmp_path), "FREEFALL_SIGNING": "bogus"},
        capture_output=True,
        text=True,
    )
    assert done.returncode == 2 and "FREEFALL_SIGNING must be adhoc or stable" in done.stderr
    assert not (tmp_path / "security.ran").exists()


def make_dry(target: str) -> str:
    if not shutil.which("make"):
        pytest.skip("needs make")
    return subprocess.run(["make", "-n", target], cwd=ROOT, capture_output=True, text=True, check=True).stdout


def test_make_app_is_stable_and_make_app_adhoc_undoes_it():
    assert "FREEFALL_SIGNING=stable scripts/install.sh" in make_dry("app")
    assert "FREEFALL_SIGNING=stable scripts/install.sh --debug" in make_dry("app-debug")
    assert "FREEFALL_SIGNING=stable scripts/install.sh" in make_dry("app-stable")  # the old name still works
    assert "FREEFALL_SIGNING=adhoc scripts/install.sh" in make_dry("app-adhoc")
    forget = make_dry("forget-signing")
    assert "security delete-keychain" in forget and "freefall-signing.keychain-db" in forget
    assert "signing-keychain.pass" in forget


def test_a_source_install_defaults_to_stable_and_the_dmg_never_does():
    install = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    assert 'FREEFALL_SIGNING="${FREEFALL_SIGNING:-stable}" "$ROOT/app/scripts/bundle.sh"' in install
    dmg = (ROOT / "scripts" / "build_dmg.sh").read_text(encoding="utf-8")
    assert 'FREEFALL_SIGNING=adhoc FREEFALL_LOCAL_SIGN=0 "$ROOT/app/scripts/bundle.sh"' in dmg
    # A bare bundle.sh stays ad hoc: only make app and install.sh ask for stable.
    assert 'SIGNING="${FREEFALL_SIGNING:-adhoc}"' in BUNDLE.read_text(encoding="utf-8")


def test_the_build_output_says_what_it_did_and_how_to_undo_it():
    text = BUNDLE.read_text(encoding="utf-8")
    assert 'echo "    signing: $SIGNED_WITH."' in text
    assert "Undo: make app-adhoc" in text
    assert "Remove the local identity: make forget-signing" in text
    assert "signing: ad hoc. Each rebuild drops macOS permissions" in text
