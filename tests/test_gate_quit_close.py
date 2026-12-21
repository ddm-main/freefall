"""Quitting an app and closing a window or tab always ask, even at risk 0,
like deleting: cmd+q and cmd+w on macOS; alt+f4, ctrl+f4, ctrl+w and ctrl+q
on Windows and Linux. Before, the gate allowed them in every acting mode
whenever the decider scored them low."""

import asyncio

import pytest

from brain_host import as_brain_host
from test_gate_bypasses import FIELD, run
from test_hold_bypass_probes import gate, in_order, wire_check

from freefall.commands import parse_line
from freefall.config import Config
from freefall.decide.fake import FakeDecider
from freefall.safety.gate import SafetyGate
from freefall.server.dispatch import WireGate
from freefall.server.session import Session

MUST_CONFIRM = [
    ("macos", "cmd+q"),
    ("macos", "cmd+w"),
    ("macos", "command+q"),
    ("macos", "cmd+shift+q"),  # log out: contains cmd+q
    ("macos", "cmd+option+w"),  # close every window
    ("macos", "cmd+shift+w"),
    ("windows", "alt+f4"),
    ("windows", "rightalt+f4"),
    ("windows", "ctrl+f4"),
    ("windows", "ctrl+w"),
    ("windows", "ctrl+shift+w"),
    ("windows", "ctrl+q"),
    ("linux", "alt+f4"),
    ("linux", "ctrl+w"),
    ("linux", "ctrl+q"),
    ("linux", "ctrl+shift+q"),
]


@pytest.mark.parametrize("platform, combo", MUST_CONFIRM)
def test_quit_and_close_confirm_at_risk_zero_without_asking_the_decider(monkeypatch, platform, combo):
    as_brain_host(monkeypatch, platform)
    decider = FakeDecider({"risk": 0})
    v = asyncio.run(SafetyGate(decider, platform=platform).check(parse_line(f"press {combo}")))
    assert v.action == "confirm" and v.reason.startswith("quits or closes:"), (combo, v)
    assert not decider.calls  # a rule, not a score
    # Losing unsaved work is not something the confirmations switch allows:
    # with confirmations off these still ask.
    off = SafetyGate(FakeDecider({"risk": 0}), platform=platform, confirmations=False)
    v = asyncio.run(off.check(parse_line(f"press {combo}")))
    assert v.action == "confirm" and v.reason.startswith("quits or closes:"), (combo, v)


@pytest.mark.parametrize("platform", ["macos", "windows", "linux"])
def test_a_held_modifier_then_q_or_w_asks_too(monkeypatch, platform):
    as_brain_host(monkeypatch, platform)
    mod = "cmd" if platform == "macos" else "control"
    gate = SafetyGate(FakeDecider({"risk": 0}), platform=platform)
    gate.held = {mod}
    for key in ("q", "w"):
        assert gate.rule_check(parse_line(f"press {key}")).action == "confirm", (platform, key)
        assert gate.rule_check(parse_line(f'type "{key}"')).action == "confirm", (platform, key)


@pytest.mark.parametrize(
    "platform, combo",
    [
        ("macos", "cmd+t"),
        ("macos", "cmd+r"),
        ("macos", "cmd+l"),
        ("windows", "ctrl+t"),
        ("windows", "win+e"),
        ("linux", "ctrl+l"),
        ("linux", "super+l"),
    ],
)
def test_other_shortcuts_do_not_ask_by_rule(monkeypatch, platform, combo):
    as_brain_host(monkeypatch, platform)
    assert SafetyGate(platform=platform).rule_check(parse_line(f"press {combo}")) is None


@pytest.mark.parametrize(
    "platform, combo", [("macos", "cmd+option+w"), ("macos", "cmd+w"), ("windows", "alt+f4"), ("linux", "ctrl+w")]
)
def test_a_model_line_that_quits_asks_and_a_no_posts_nothing(monkeypatch, platform, combo):
    """Over the real wire, in Background mode, at a low risk score: the
    client gets a confirmation, never the key press."""
    ran, asked = run(monkeypatch, [FIELD], f'press {combo}\ndone "closed"\n', platform=platform)
    assert len(asked) == 1 and not any(line.startswith("press") for line in ran), (ran, asked)


# The Windows and Linux clients report held keys as ctrl, alt and win (they
# only lowercase), while the gate's rules say control, option and cmd. Before,
# a reported ["alt"] then `press f4` ran without asking.
REPORTED_NAMES = [
    (platform, reported, line, reason)
    for platform in ("windows", "linux")
    for reported, line, reason in [
        (["alt"], "press f4", "quits or closes:"),
        (["ctrl"], "press w", "quits or closes:"),
        (["ctrl"], 'type "q"', "quits or closes:"),
        (["rightctrl"], "press q", "quits or closes:"),
        (["CTRL"], "press w", "quits or closes:"),
        (["ctrl"], "press enter", "sends:"),
        (["ctrl"], "press return", "sends:"),
    ]
] + [
    ("macos", ["command"], "press q", "quits or closes:"),
    ("windows", ["alt", "ctrl"], "press f4", "quits or closes:"),
]


@pytest.mark.parametrize("platform, reported, line, reason", REPORTED_NAMES)
def test_a_held_key_the_client_names_its_own_way_counts(monkeypatch, platform, reported, line, reason):
    as_brain_host(monkeypatch, platform)
    verdicts, asked = wire_check(reported, [line], platform=platform)
    assert verdicts[0].action == "deny" and verdicts[0].reason.startswith(reason), (reported, line, verdicts)
    assert asked and asked[0][0] == line


def test_reported_names_map_to_the_gate_names(monkeypatch):
    as_brain_host(monkeypatch, "windows")
    s = Session(Config(decider="fake"))
    try:
        s.platform = "windows"
        s.state["held"] = ["ctrl", "alt", "win", "rightalt", "Shift", "mouse_left", "fn"]
        assert WireGate(s, FakeDecider({"risk": 0})).reported_held() == {
            "control",
            "option",
            "cmd",
            "shift",
            "mouse",
            "fn",
        }
    finally:
        s.tasks.close()


@pytest.mark.parametrize("platform, reported, line", [("windows", ["alt"], "press f4"), ("linux", ["ctrl"], "press w")])
def test_a_reported_close_still_asks_with_confirmations_off(monkeypatch, platform, reported, line):
    as_brain_host(monkeypatch, platform)
    verdicts, asked = wire_check(reported, [line], confirmations=False, platform=platform)
    assert verdicts[0].action == "deny" and verdicts[0].reason.startswith("quits or closes:")
    assert asked and asked[0][0] == line


@pytest.mark.parametrize(
    "platform, lines",
    [
        ("macos", ["hold cmd", 'type "q\\n"']),  # multiline text is named first
        ("macos", ["hold cmd", "hold delete", "press q"]),  # the delete combo is named first
        ("macos", ["press cmd+delete+q"]),
        ("macos", ["press cmd+q+delete"]),
        ("windows", ["hold ctrl", 'type "q\\n"']),
        ("windows", ["press shift+delete+alt+f4"]),
        ("linux", ["hold ctrl", "hold delete", "press w"]),
    ],
)
def test_a_close_named_after_another_rule_still_asks_with_confirmations_off(monkeypatch, platform, lines):
    """Another rule (multiline text, a delete combo) reads the line first;
    the close inside it must still ask with confirmations off. Nobody answers
    here, so asking ends in a refusal."""
    as_brain_host(monkeypatch, platform)
    verdicts = asyncio.run(in_order(gate(platform, confirmations=False), lines))
    *before, last = verdicts
    assert all(v.action == "allow" for v in before), [(v.action, v.reason) for v in before]
    assert last.action == "deny" and last.reason.startswith("quits or closes:"), (lines, last)


@pytest.mark.parametrize("platform", ["windows", "linux"])
def test_a_reported_ctrl_send_does_not_ask_with_confirmations_off(monkeypatch, platform):
    # Only quit and close override the switch; a send shortcut follows it.
    as_brain_host(monkeypatch, platform)
    verdicts, asked = wire_check(["ctrl"], ["press enter"], confirmations=False, platform=platform)
    assert verdicts[0].action == "allow" and verdicts[0].reason.startswith("sends:") and asked == []
