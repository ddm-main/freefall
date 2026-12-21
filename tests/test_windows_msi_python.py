"""The Windows MSI bundles the python.org embeddable Python, signed by the PSF.

Public #810: on Windows 11 with Smart App Control (only signed or reputable
code runs), the unsigned _asyncio.pyd and _overlapped.pyd of the
python-build-standalone CPython were blocked, so the brain could not start.
The build script now pins the python.org embed-amd64 zip by version and
SHA-256, checks every python.org binary's Authenticode signature, and the CI
and release jobs provide a host Python of the same minor version for pip.
These checks read the files only; the MSI itself is built on Windows in CI.
"""

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / "clients/windows/packaging/build-msi.ps1").read_text(encoding="utf-8")
LAUNCHER = (ROOT / "clients/windows/packaging/freefall-brain.cmd").read_text(encoding="utf-8")
WORKFLOWS = {
    name: (ROOT / ".github/workflows" / name).read_text(encoding="utf-8") for name in ("ci.yml", "release.yml")
}


def default(param: str) -> str:
    m = re.search(rf'\$({param}) = "([^"]+)"', SCRIPT)
    assert m, f"no default for -{param}"
    return m.group(2)


def msi_job(text: str) -> str:
    m = re.search(r"(?ms)^  msi:\n(.*?)(?=^  [\w-]+:\n|\Z)", text)
    assert m, "no msi job"
    return m.group(1)


def test_the_bundled_python_is_the_pinned_python_org_embeddable_zip():
    version, sha = default("PythonVersion"), default("PythonSha256")
    assert re.fullmatch(r"3\.\d+\.\d+", version)
    assert re.fullmatch(r"[0-9a-f]{64}", sha)
    assert "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-embed-amd64.zip" in SCRIPT
    assert "Get-FileHash -Algorithm SHA256" in SCRIPT
    # No unsigned standalone CPython, and no URL or checksum from outside the script.
    assert "python-build-standalone" not in SCRIPT.split("#>", 1)[1]
    assert "install_only" not in SCRIPT
    assert "$PythonUrl =" in SCRIPT and "Mandatory" not in SCRIPT


def test_every_python_org_binary_needs_its_exact_signer():
    # Status Valid, and the signer matched by thumbprint and exact common name,
    # never by substring: the PSF for everything except the two Visual C++
    # runtime DLLs, which Microsoft signs.
    assert "Get-AuthenticodeSignature" in SCRIPT and '$sig.Status -eq "Valid"' in SCRIPT
    assert '$PsfName = "Python Software Foundation"' in SCRIPT
    assert '$MsFiles = @("vcruntime140.dll", "vcruntime140_1.dll")' in SCRIPT
    assert "$cn -ceq $PsfName -and $PsfThumbprints -ccontains $thumb" in SCRIPT
    assert "$MsSigners.ContainsKey($thumb) -and $cn -ceq $MsSigners[$thumb]" in SCRIPT
    assert (
        "-notmatch" not in SCRIPT
        and "-match " not in SCRIPT
        and "-like" not in SCRIPT.split("$PeFilter", 1)[1].split('Write-Host "3/4')[0]
    )
    psf = re.search(r"\$PsfThumbprints = @\((.*?)\n\)", SCRIPT, re.S).group(1)
    ms = dict(re.findall(r'"([0-9A-F]+)" = "([^"]+)"', re.search(r"\$MsSigners = @\{(.*?)\n\}", SCRIPT, re.S).group(1)))
    thumbs = re.findall(r'"([0-9A-F]+)"', psf) + list(ms)
    assert len(thumbs) == 5 and all(re.fullmatch(r"[0-9A-F]{40}", t) for t in thumbs)
    # The runtime DLLs' own signature, and the Windows system catalog's that a
    # Windows runner reported for vcruntime140_1.dll (public msi job, 49a36d7).
    assert ms == {
        "2650247AC56048BC7928663C02733D25898A1D6E": "Microsoft Windows Software Compatibility Publisher",
        "AD714D3C4B2B794A95441375C954130E9109EF4C": "Microsoft Windows",
    }
    for ext in (".exe", ".dll", ".pyd"):
        assert f'"{ext}"' in SCRIPT


def test_every_signature_mismatch_is_listed_before_failing():
    check = SCRIPT.split("$Unexpected = @()", 1)[1].split('Write-Host "3/4')[0]
    loop, after = check.split("if ($Unexpected.Count -gt 0)", 1)
    assert "throw" not in loop, "the loop must collect every mismatch, not stop at the first"
    assert "foreach ($line in $Unexpected) { Write-Host" in after and "throw" in after


def test_dependencies_install_from_the_windows_hash_lock():
    assert "& $HostPython -I $LockTool check-lock --target windows" in SCRIPT
    assert '$env:PIP_CONFIG_FILE = "nul"' in SCRIPT and 'Name -like "PIP_*"' in SCRIPT
    assert '"--no-deps"' in SCRIPT
    assert (
        '$Locked = @("--require-hashes", "--only-binary", ":all:", "--index-url", "https://pypi.org/simple", "-r", $Lock)'
        in SCRIPT
    )
    assert "& $Pip @Common @Locked --target $SitePackages --report $Report" in SCRIPT
    assert "check-report --target windows --report $Report" in SCRIPT
    assert "--no-build-isolation --no-index $Root" in SCRIPT
    # Nothing installs from an unhashed resolution any more.
    assert "--only-binary=:all: $Root" not in SCRIPT


def test_site_packages_is_on_the_embeddable_path_and_pip_runs_on_a_matching_host():
    # The ._pth file is the whole sys.path of an embeddable Python.
    assert '"Lib\\site-packages", "import site"' in SCRIPT
    assert "it must be $Want, like the embeddable Python" in SCRIPT


def test_the_brain_starts_isolated():
    assert '"%~dp0brain\\python\\python.exe" -I -B -m freefall.cli serve %*' in LAUNCHER


def test_ci_and_release_build_the_msi_with_a_host_python_of_the_same_minor():
    minor = ".".join(default("PythonVersion").split(".")[:2])
    for name, text in WORKFLOWS.items():
        assert "FREEFALL_PY_URL" not in text and "FREEFALL_PY_SHA256" not in text, name
        job = msi_job(text)
        assert "actions/setup-python@" in job, name
        assert f'python-version: "{minor}"' in job, name
        assert "build-msi.ps1 -HostPython python" in job, name


@pytest.fixture
def dmg():
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import dmg_brain

        yield dmg_brain
    finally:
        sys.path.remove(str(ROOT / "scripts"))


def test_the_windows_lock_matches_the_pins_with_pywin32_and_without_mac_packages(dmg):
    minor = ".".join(default("PythonVersion").split(".")[:2])
    assert dmg.WINDOWS_PY_MINOR == minor
    pins = dmg.check_target_lock("windows")  # raises on any difference
    lock = dmg.parse_lock(dmg.WINDOWS_LOCK.read_text())
    assert set(lock) == set(pins) and lock["pywin32"][0] == "312" and "setuptools" in lock
    assert not any(n.startswith("pyobjc") for n in lock) and "onnxruntime" not in lock
    # The macOS lock is unchanged: pywin32 only applies on win32.
    assert "pywin32" not in dmg.parse_lock(dmg.LOCK.read_text())
    dmg.check_target_lock("macos")


def test_markers_are_evaluated_strictly(dmg):
    assert dmg._for_platform("pywin32==312; sys_platform == 'win32'", "win32", "3.13")
    assert not dmg._for_platform("pywin32==312; sys_platform == 'win32'", "darwin", "3.13")
    both = "onnx-asr==0.10.0; python_version >= '3.12' and python_version < '3.14'"
    assert dmg._for_platform(both, "win32", "3.13") and not dmg._for_platform(both, "win32", "3.14")
    with pytest.raises(SystemExit, match="unsupported marker"):
        dmg._for_platform("x==1; platform_machine == 'arm64'", "darwin", "3.13")
