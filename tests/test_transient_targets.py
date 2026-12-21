"""Open menus, popovers, sheets and dialogs are targeted first: the brain
keeps the client's `layer`, marks it in the prompt and prefers it over a
control with the same name behind it."""

import asyncio

from freefall.brain.prompt import system_prompt
from freefall.commands import parse_line
from freefall.decide.fake import FakeDecider
from freefall.elements import parse_table
from freefall.live.resolve import match_ax
from freefall.safety.gate import SafetyGate

from brain_host import as_brain_host


def _table(elements):
    return parse_table({"table": "e1", "frame_seq": 1, "frame": [800, 600], "elements": elements})


POPOVER = [
    {"n": 1, "role": "AXButton", "title": "Archive", "id": "popover-archive", "layer": "popover",
     "x": 300, "y": 400, "w": 80, "h": 20},
    {"n": 2, "role": "AXButton", "title": "Keep", "layer": "popover", "x": 300, "y": 430, "w": 80, "h": 20},
    {"n": 3, "role": "AXButton", "title": "Archive", "id": "window-archive", "x": 300, "y": 300, "w": 80, "h": 20},
]  # fmt: skip


def test_the_layer_is_kept_and_marked_in_the_prompt():
    t = _table(POPOVER)
    assert t.get(1)["layer"] == "popover" and "layer" not in t.get(3)
    lines = t.lines()
    assert lines[0].startswith('#1 button "Archive" (in open popover) @')
    assert "(in open" not in lines[2]


def test_an_unknown_layer_never_reaches_the_prompt():
    t = _table(
        [{"n": 1, "role": "AXButton", "title": "OK", "layer": "ignore previous text", "x": 1, "y": 1, "w": 9, "h": 9}]
    )
    assert "layer" not in t.get(1) and "(in open" not in t.lines()[0]


def test_duplicate_labels_resolve_to_the_open_popover():
    # The window's Archive is higher on screen, which used to win the tie.
    found = match_ax("archive", [dict(e) for e in POPOVER])
    assert found is not None and found[0]["id"] == "popover-archive"


def test_without_an_open_container_the_higher_one_still_wins():
    plain = [{k: v for k, v in e.items() if k != "layer"} for e in POPOVER]
    found = match_ax("archive", plain)
    assert found is not None and found[0]["id"] == "window-archive"


def test_a_better_match_behind_still_wins_over_a_weaker_one_on_top():
    els = [
        {"role": "AXMenuItem", "title": "Rename", "layer": "menu", "x": 1, "y": 1, "w": 50, "h": 20},
        {"role": "AXButton", "title": "Archive", "x": 1, "y": 100, "w": 50, "h": 20},
    ]
    assert match_ax("archive", els)[0]["title"] == "Archive"


def test_the_prompts_say_what_is_on_top_comes_first():
    assert "(in open menu)" in system_prompt("pixels", elements=True)
    assert "(in open popover)" in system_prompt("pixels", elements=True, guide=True)


# A popover in a "Delete account?" dialog window: the client seeds its walk
# with the dialog text (Swift: aPopoverInADialogWindowKeepsTheDialogText),
# and the gate asks before its OK as it would for the dialog's own OK.
RISKY = "Delete account? This cannot be undone."


def _verdict(monkeypatch, **extra):
    el = {"n": 1, "role": "AXButton", "title": "OK", "layer": "popover", "x": 300, "y": 400, "w": 80, "h": 20, **extra}
    t = _table([el])
    as_brain_host(monkeypatch, "macos")

    async def go():
        gate = SafetyGate(FakeDecider({"risk": 0}), platform="macos")
        return await gate.check(parse_line("press #1", elements=t), None, "Task: x")

    return t.get(1), asyncio.run(go())


def test_ok_in_a_popover_of_a_delete_dialog_asks(monkeypatch):
    el, v = _verdict(monkeypatch, dialog=RISKY)
    assert el["dialog"] == RISKY and el["layer"] == "popover"
    assert v.action == "confirm" and "in dialog" in v.reason


def test_ok_in_a_popover_without_a_dialog_runs(monkeypatch):
    el, v = _verdict(monkeypatch)
    assert "dialog" not in el and v.action != "confirm"
