"""Release-lead checks for `open` links (#134, public #543).

Only http, https and mailto may be opened. file, javascript, data, custom
app schemes and anything that would start a program are refused before a
line reaches a client, by the parser and by the instant path. Opening a mail
draft is fine; sending it still asks.
"""

import asyncio

import pytest

from freefall import instant
from freefall.commands import Command, Rejected, parse_line, quote
from freefall.safety.gate import SafetyGate
from freefall.types import Frame
from brain_host import as_brain_host


@pytest.fixture(autouse=True)
def _mac_brain(monkeypatch):
    # The gates in this file name macOS: the brain reads key names like a Mac
    # on every runner (tests/conftest.py).
    as_brain_host(monkeypatch, "macos")


MUST_DENY_SCHEME = [
    "file:///Applications/Calculator.app",
    "FILE:///etc/passwd",
    "javascript:alert(1)",
    "JavaScript:alert(document.cookie)",
    "data:text/html,<script>alert(1)</script>",
    "data:application/x-sh;base64,ZWNobyBoaQ==",
    "vbscript:msgbox(1)",
    "ftp://example.org/file",
    "ssh://user@example.org",
    "smb://server/share",
    "afp://server/share",
    "vnc://example.org",
    "tel:+15555550100",
    "facetime:someone@example.org",
    "x-apple.systempreferences:com.apple.preference.security",
    "itms-apps://apps.apple.com/app/id1",
    "vscode://file/tmp/run.sh",
    "slack://open",
    "zoommtg://zoom.us/join",
    "shortcuts://run-shortcut?name=Anything",
    "applescript://com.apple.scripteditor?action=new&script=do%20shell%20script",
    "terminal:ls",
    "custom-app:run",
]

MUST_DENY_INVALID = [
    "https://user:secret@example.org",
    "https://example.org\\@evil.example",
    "https://example.org/%0Aheader",
    "https://example.org/%E2%80%AEfdp.exe",  # right-to-left override
    "mailto:a@example.org?cc=b@example.org",
    "mailto:a@example.org?bcc=b@example.org",
    "mailto:a@example.org?attach=/etc/passwd",
    "mailto:a@example.org?subject=x%0D%0ABcc:b@example.org",
    "mailto:a@example.org,b@example.org",
    "mailto:a@example.org#fragment",
]

MUST_ALLOW = [
    "https://example.org",
    "http://example.org/path?q=1",
    "HTTPS://Example.org/a#top",
    "mailto:a@example.org",
    "mailto:a@example.org?subject=Hello%20there&body=See%20you%20at%205",
]


@pytest.mark.parametrize("address", MUST_DENY_SCHEME)
def test_must_deny_schemes(address):
    cmd = parse_line("open " + quote(address))
    assert isinstance(cmd, Rejected) and "open_scheme_refused" in cmd.reason
    # Typed as a request: refused at once, never handed to a planner.
    intent = instant.match("open " + quote(address))
    assert intent is not None
    with pytest.raises(instant.InstantError, match="open_scheme_refused"):
        instant.plan(intent, 640, 400)


@pytest.mark.parametrize("address", MUST_DENY_INVALID)
def test_must_deny_malformed_or_extra_mail_fields(address):
    cmd = parse_line("open " + quote(address))
    assert isinstance(cmd, Rejected), address


@pytest.mark.parametrize("address", MUST_ALLOW)
def test_must_allow_web_links_and_mail_drafts(address):
    cmd = parse_line("open " + quote(address))
    assert isinstance(cmd, Command) and cmd.args["text"] == address
    assert SafetyGate(platform="macos").needs_risk_check(cmd)  # still checked by the gate


def frame():
    return Frame(seq=1, t=0.0, width=640, height=400, jpeg=b"")


@pytest.mark.parametrize(
    "platform, line",
    [
        ("macos", "press cmd+shift+d"),
        ("macos", "press cmd+return"),
        ("windows", "press ctrl+return"),
        ("windows", "press alt+s"),
        # Linux uses the same send shortcuts as Windows.
        ("linux", "press ctrl+enter"),
        ("linux", "press alt+s"),
    ],
)
def test_sending_the_draft_still_asks(platform, line, monkeypatch):
    # A mail draft opened by `open "mailto:..."` is sent with Mail's
    # Cmd+Shift+D or Cmd+Return on a Mac, and with Outlook's Ctrl+Enter or
    # Alt+S on Windows and Linux: the gate asks for each, whatever the score.
    as_brain_host(monkeypatch, platform)
    gate = SafetyGate(platform=platform)
    verdict = asyncio.run(gate.check(parse_line(line), frame(), "Task: email Sam the notes"))
    assert verdict.action == "confirm", verdict
    assert "send" in verdict.reason
