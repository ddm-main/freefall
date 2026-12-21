"""The Windows and Linux clients send the `dialog` field of an element (the
title and text of the dialog, alert or file chooser it sits in), as the Mac
client does, so the safety gate's dialog floor and the routine replay's
dialog skip work on their elements too.

The elements come from clients/core/fixtures/dialog_elements.json, which the
Rust test `dialog_elements_match_the_shared_fixture` (clients/core/tests/
spec.rs) checks against the clients' own element table: both sides read the
same payload. No real model is called.
"""

import json
from pathlib import Path

import pytest

from freefall.commands import Command, element_dialog, parse_line
from freefall.elements import parse_table
from freefall.safety.gate import SafetyGate
from freefall.tasks.routines import Step

from test_gate_bypasses import run

FIXTURE = Path(__file__).resolve().parents[1] / "clients/core/fixtures/dialog_elements.json"
DIALOG = "Delete report? Report 12 will be deleted. This cannot be undone."


def elements() -> list[dict]:
    return json.loads(FIXTURE.read_text())["elements"]


def table(els=None):
    fixture = json.loads(FIXTURE.read_text())
    return parse_table(
        dict(table="t1", frame_seq=1, frame=fixture["frame"], elements=els or fixture["elements"], truncated=False)
    )


def command(line, t=None) -> Command:
    t = t or table()
    cmd = parse_line(line, width=t.width, height=t.height, elements=t)
    assert isinstance(cmd, Command)
    return cmd


def test_the_rust_table_carries_the_dialog_text():
    t = table()
    assert element_dialog(t.elements[2]) == DIALOG
    assert element_dialog(t.elements[1]) == ""


def test_the_floor_fires_for_ok_in_a_rust_client_dialog():
    assert SafetyGate.floor(command("press #2")) == f'target is button "OK" in dialog "{DIALOG}"'
    assert SafetyGate.floor(command("press #3")) == "", "Cancel backs out"
    # The same OK without the field (the clients before this change): no floor.
    bare = [{k: v for k, v in e.items() if k != "dialog"} for e in elements()]
    assert SafetyGate.floor(command("press #2", table(bare))) == ""


@pytest.mark.parametrize("platform", ["windows", "linux"])
def test_ok_in_a_delete_dialog_asks_on_windows_and_linux(monkeypatch, platform):
    ran, asked = run(monkeypatch, elements(), 'press #2\ndone "deleted"\n', platform=platform)
    assert asked == [f'press #2 (button "OK" in dialog "{DIALOG}")']
    assert "press #2" not in ran


@pytest.mark.parametrize("platform", ["windows", "linux"])
def test_cancel_in_a_delete_dialog_runs_on_windows_and_linux(monkeypatch, platform):
    ran, asked = run(monkeypatch, elements(), 'press #3\ndone "kept"\n', platform=platform)
    assert asked == [] and "press #3" in ran


def test_routine_replay_skips_a_rust_client_element_in_a_dialog():
    step = Step("press", "button", "OK")
    assert step.resolve(table(), "delete the report") is None
    bare = [{k: v for k, v in e.items() if k != "dialog"} for e in elements()]
    resolved = step.resolve(table(bare), "delete the report")
    assert resolved is not None and resolved.raw == "press #2"
