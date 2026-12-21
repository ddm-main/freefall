"""`freefall doctor` reports Freefall.app's own permissions, not only the terminal's.

X, 16 Dec: an AI agent installed Freefall and then it "does not take input".
The agent ran `freefall doctor` in its terminal, which checked the terminal's
permissions and said to turn on the terminal. Freefall.app had none. The app
now records its own grants (readiness.json) and doctor words the fixes for it.
"""

import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from freefall import app_status, cli
from freefall.config import Config

NOW = 1_800_000_000.0  # 2027-01-15


def status(**over):
    base = {
        "version": 1,
        "checked_at": "2027-01-15T07:57:00Z",
        "app_path": "/Applications/Freefall.app",
        "screen_recording": True,
        "accessibility": True,
        "microphone": "allowed",
        "model_key": "saved",
        "provider": "OpenAI",
        "problems": [],
    }
    base.update(over)
    return base


def write(home, data):
    path = app_status.status_path(home)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(data) if not isinstance(data, str) else data)
    return path


def test_all_allowed_reports_ok_and_no_fix(tmp_path):
    lines, fixes = app_status.report(status(), None, now=NOW)
    assert fixes == []
    assert "recorded by the app 3 min ago, /Applications/Freefall.app" in lines[0]
    assert any(line.split() == ["Screen", "Recording", "ok"] for line in lines)
    assert any("Talk shortcut" in line and line.endswith("ok") for line in lines)


def test_missing_grants_name_freefall_not_the_terminal():
    s = status(screen_recording=False, accessibility=False, microphone="denied")
    lines, fixes = app_status.report(s, None, now=NOW)
    text = "\n".join(fixes)
    assert len(fixes) == 3
    assert "Screen Recording is off for Freefall" in text
    assert "Accessibility is off for Freefall" in text and "System & App Protection Override" in text
    assert "the microphone is off for Freefall" in text
    assert text.count("turn on Freefall (not this terminal)") == 2
    assert "MISSING" in "\n".join(lines) and "DENIED" in "\n".join(lines)


def test_talk_shortcut_problem_is_a_fix():
    _, fixes = app_status.report(status(talk_shortcut_problem="⌥Space is already used by another app."), None, now=NOW)
    assert fixes == [
        "Freefall.app's talk shortcut does not work: ⌥Space is already used by another app. "
        "Pick another in Freefall > Settings > Shortcuts."
    ]


def test_mic_not_asked_is_not_a_problem():
    lines, fixes = app_status.report(status(microphone="not-asked"), None, now=NOW)
    assert fixes == []
    assert any("not asked yet" in line for line in lines)


def test_installed_app_without_a_check_says_to_open_it_once(tmp_path, monkeypatch):
    monkeypatch.setattr(
        app_status, "APP_PLACES", (tmp_path / "nowhere/Freefall.app", Path("Applications/Freefall.app"))
    )
    assert app_status.installed_app(tmp_path) is None
    app = tmp_path / "Applications" / "Freefall.app"
    app.mkdir(parents=True)
    assert app_status.installed_app(tmp_path) == app
    lines, fixes = app_status.report(None, app, now=NOW)
    assert "no check recorded yet" in lines[0]
    assert "open -a Freefall" in fixes[0] and "belong to this terminal, not to Freefall.app" in fixes[0]


def test_no_app_and_no_check_is_cli_only():
    lines, fixes = app_status.report(None, None, now=NOW)
    assert fixes == [] and "CLI only" in lines[0]


@pytest.mark.parametrize(
    "bad", ["not json", json.dumps([1]), json.dumps(status(version=2)), json.dumps(status(accessibility="yes"))]
)
def test_unreadable_or_foreign_files_are_ignored(tmp_path, bad):
    assert app_status.read_status(write(tmp_path, bad)) is None


def test_check_reads_the_file_from_home(tmp_path):
    write(tmp_path, status(screen_recording=False))
    lines, fixes, has_app = app_status.check(tmp_path, now=NOW)
    assert has_app
    assert len(fixes) == 1 and "Screen Recording" in fixes[0]


@pytest.mark.parametrize(("ago", "words"), [(30, "just now"), (3 * 3600, "3 h ago"), (3 * 86400, "3 days ago")])
def test_age_words(ago, words):
    assert app_status._age("2027-01-15T08:00:00Z", NOW + ago) == words


def test_doctor_fixes_leave_the_terminal_out_when_the_app_is_installed(monkeypatch):
    for k in ("OPENROUTER_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.setenv(k, "x")
    perms = [("Screen Recording", "MISSING", ""), ("Accessibility", "MISSING", ""), ("Microphone", "DENIED", "")]
    cfg = Config()
    with_app = cli.doctor_fixes(perms, {"openrouter", "openai"}, set(), cfg, host_app="Ghostty", app_installed=True)
    assert with_app == []
    cli_only = cli.doctor_fixes(perms, {"openrouter", "openai"}, set(), cfg, host_app="Ghostty")
    assert len(cli_only) == 3 and "turn on Ghostty" in "\n".join(cli_only)


def run_doctor(monkeypatch, capsys, tmp_path, app_status_data, perms):
    """`freefall doctor` with a stubbed host: the app's status file in tmp_path,
    the terminal's permissions `perms`, keys for the default model."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "x")
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    write(tmp_path, app_status_data)
    real_check = app_status.check  # the conftest's, pinned to an empty home
    monkeypatch.setattr(app_status, "check", lambda: real_check(tmp_path))
    monkeypatch.setattr(cli, "_config_from_args", lambda args: Config())
    monkeypatch.setattr(cli, "_perm_checks", lambda: perms)
    monkeypatch.setattr(cli, "_local_servers", AsyncMock(return_value=[]))
    monkeypatch.setattr(cli, "_port_open", lambda *args: True)
    monkeypatch.setattr(cli, "app_selection", lambda: ("OpenAI", True))
    monkeypatch.setattr(cli, "_host_app", lambda: "Ghostty")
    monkeypatch.setattr(cli, "agent_accounts_check", lambda: [])
    for check in ("pointer_check", "voice_check", "chatgpt_plan_check"):
        monkeypatch.setattr(cli, check, lambda cfg: ("ok", None))
    from freefall.capture import displays

    monkeypatch.setattr(displays, "list_displays", lambda: [])
    monkeypatch.setattr(displays, "cursor_position", lambda: (0, 0))
    assert cli.main(["doctor"]) == 0
    return capsys.readouterr().out


@pytest.mark.skipif(sys.platform != "darwin", reason="Freefall.app is macOS only")
def test_doctor_prints_the_app_section_and_demotes_terminal_rows(monkeypatch, capsys, tmp_path):
    out = run_doctor(
        monkeypatch, capsys, tmp_path, status(accessibility=False), [("Screen Recording", "MISSING", "capture")]
    )
    # Doctor wraps to the terminal width, and the public CLI name is longer.
    flat = " ".join(out.split())
    assert "Permissions of Ghostty, the app that runs this terminal (only for freefall run here):" in flat
    assert "Freefall.app's own permissions (recorded by the app" in flat
    fixes = flat.split("To fix (")[1]
    assert "Accessibility is off for Freefall" in fixes
    assert "turn on Ghostty" not in fixes
    assert "Note (only for freefall run in this terminal, Freefall.app does not need it)" in flat


@pytest.mark.skipif(sys.platform != "darwin", reason="Freefall.app is macOS only")
def test_app_ready_but_terminal_not_points_to_the_app_not_the_cli_run(monkeypatch, capsys, tmp_path):
    """Review of 971b8853: with the app ready and the terminal lacking grants, doctor said
    "All good. Try ... freefall run", which fails in that terminal and sends people back to granting it."""
    out = run_doctor(monkeypatch, capsys, tmp_path, status(), [("Screen Recording", "MISSING", "capture")])
    assert "To fix (" not in out
    assert "All good. Try a request in Freefall.app" in out
    assert "freefall run --text" not in out.split("All good.")[1]


@pytest.mark.skipif(sys.platform != "darwin", reason="Freefall.app is macOS only")
def test_app_and_terminal_ready_offer_both(monkeypatch, capsys, tmp_path):
    out = run_doctor(monkeypatch, capsys, tmp_path, status(), [("Screen Recording", "ok", "capture")])
    line = out.split("All good.")[1]
    assert "Try a request in Freefall.app" in line and "From this terminal: freefall run --text" in line


def test_all_good_line():
    assert cli.all_good_line(False, True).startswith("All good. Try a safe dry run: freefall run")
    assert "freefall run" not in cli.all_good_line(True, False)
    assert cli.all_good_line(True, True).endswith(cli.CLI_TRY)
