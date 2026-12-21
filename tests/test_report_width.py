"""`freefall doctor`'s report has to read on the terminal it is printed to.

On a 40-column window (a split pane, a phone SSH session, Windows Terminal at
half width) every long line ran back to the margin, so the fix list lost its
numbers and the brain's status wrapped into the next line's text. The report
now wraps its own free text to the terminal width, with continuation lines
indented under the text they belong to, and prints exactly as before on a
terminal wide enough to hold the line.
"""

from __future__ import annotations

import re
from unittest.mock import AsyncMock

import pytest

from freefall import cli
from freefall.config import Config


@pytest.fixture
def doctor(monkeypatch, capsys, tmp_path):
    cfg = Config(
        provider="openai:gpt-6-luna",
        decider="local",
        key_envs={"openai": ["TEST_OPENAI_KEY"]},
        data_dir=str(tmp_path / "a data folder with a long enough name to need wrapping"),
    )
    monkeypatch.setattr(cli, "_config_from_args", lambda args: cfg)
    monkeypatch.setattr(cli, "_perm_checks", lambda: [("Screen Recording", "granted", "needed to see the screen")])
    monkeypatch.setattr(cli, "_local_servers", AsyncMock(return_value=[]))
    monkeypatch.setattr(cli, "_port_open", lambda *args: False)
    monkeypatch.setattr(cli, "app_selection", lambda: (None, None))
    for check in ("pointer_check", "voice_check", "chatgpt_plan_check"):
        monkeypatch.setattr(cli, check, lambda cfg: ("off", None))
    monkeypatch.setattr(cli, "agent_accounts_check", lambda: [])
    monkeypatch.setattr(cli, "doctor_notes", lambda cfg: [])
    monkeypatch.delenv("TEST_OPENAI_KEY", raising=False)

    from freefall.capture import displays

    monkeypatch.setattr(displays, "list_displays", lambda: [])
    monkeypatch.setattr(displays, "cursor_position", lambda: (0, 0))

    def run(columns: int) -> list[str]:
        monkeypatch.setenv("COLUMNS", str(columns))
        assert cli.main(["doctor"]) == 0
        return capsys.readouterr().out.splitlines()

    return run


def fits(line: str, columns: int) -> bool:
    """A line fits when it is short enough, or when its longest word is a
    single token (a URL or a path) that nothing can break."""
    if len(line) <= columns:
        return True
    return max((len(word) for word in line.split()), default=0) > columns - 4


@pytest.mark.parametrize("columns", [40, 60, 100])
def test_no_line_runs_past_the_terminal(doctor, columns):
    lines = doctor(columns)
    assert lines
    too_wide = [line for line in lines if not fits(line, columns)]
    assert not too_wide, too_wide


def test_a_long_line_keeps_every_word_when_it_wraps(doctor):
    narrow = " ".join(doctor(40))
    assert "freefall serve" in narrow  # the tail of the brain line survives the wrap
    assert "not running" in narrow


def test_a_wide_terminal_prints_the_line_whole(doctor):
    lines = doctor(200)
    brain = [line for line in lines if line.startswith("Brain on 127.0.0.1:8765:")]
    assert len(brain) == 1
    assert "freefall serve" in brain[0]


def test_the_fix_list_keeps_its_numbers_on_a_narrow_terminal(doctor):
    lines = doctor(40)
    start = next(i for i, line in enumerate(lines) if line.startswith("To fix ("))
    items = [line for line in lines[start + 1 :] if line.strip()]
    assert items, lines[start:]
    numbered = [line for line in items if re.match(r"^  \d+\. ", line)]
    assert [int(line.split(".")[0]) for line in numbered] == list(range(1, len(numbered) + 1))
    for line in items:
        if not re.match(r"^  \d+\. ", line):
            assert line.startswith("     "), line  # under the words, not at the margin


def test_a_very_narrow_terminal_stops_at_the_floor_instead_of_crashing(doctor):
    lines = doctor(5)
    assert lines
    # the floor keeps the report at the width of its own columns, not at 141
    assert all(fits(line, 32) for line in lines)
