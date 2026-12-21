"""A delete shortcut split across hold and press lines must still ask.

Ports public #332 (chenyangsu) as dev's gate takes it. The probes follow
the categories of Adel Dahani's (Platform) review of #332: reverse order,
modifier orders and right-hand keys, mixed chords, splits across other
actions, every sequence again with concurrent assess() and in-order
finalize() (the way the brain streams lines), Windows and Linux key names,
and controls. No real model: a fake decider scores every action 0, so only
the combo rules can make a line ask; nobody confirms, so an ask is a deny.
"""

import asyncio

import pytest

from brain_host import as_brain_host

from freefall.commands import parse_line
from freefall.config import Config
from freefall.decide.fake import FakeDecider
from freefall.safety.gate import SafetyGate
from freefall.server.dispatch import WireGate
from freefall.server.session import Session

MAC_SPLITS = [
    # public #332's own cases
    ["hold cmd", "press delete"],
    ["hold rightcmd", "press delete"],
    ["hold cmd", "hold shift", "press delete"],
    ["hold cmd", "hold option", "press delete"],
    ["hold cmd", "hold delete"],
    # reverse order: the key is down first, the modifier joins it
    ["hold delete", "press cmd"],
    ["hold delete", "hold cmd"],
    ["hold backspace", "hold command"],
    # modifier orders and right-hand keys
    ["hold shift", "hold cmd", "press delete"],
    ["hold option", "hold rightcmd", "press delete"],
    ["hold rightcmd", "hold rightshift", "press delete"],
    # mixed: part held, part pressed
    ["hold cmd", "press shift+delete"],
    ["hold cmd", "press option+delete"],
    # split across other actions
    ["hold cmd", "wait 100", "press delete"],
    ["hold cmd", "move 10 10", "hold mouse", "press delete"],
    ["hold cmd", "press t", "press delete"],
    ["hold cmd", "hold shift", "release shift", "press delete"],
    ["hold cmd", "move 10 10", "hold mouse", "release mouse", "press delete"],
]

PC_SPLITS = [
    ["hold shift", "press forwarddelete"],
    ["hold forwarddelete", "hold shift"],
    ["hold rightshift", "hold forwarddelete"],
]


def gate(platform="macos", **kw):
    return SafetyGate(FakeDecider({"risk": 0}), live=True, platform=platform, **kw)


async def in_order(g, lines):
    return [await g.check(parse_line(line)) for line in lines]


async def streamed(g, lines):
    """Assess every line at once, before any has run, then finalize in
    order: what the brain does with a streamed turn."""
    cmds = [parse_line(line) for line in lines]
    assessed = await asyncio.gather(*(g.assess(c) for c in cmds))
    return [await g.finalize(c, v) for c, v in zip(cmds, assessed)]


def asks_last(verdicts):
    *before, last = verdicts
    assert all(v.action == "allow" for v in before), [(v.action, v.reason) for v in before]
    assert last.action == "deny" and last.reason.startswith("deletes:") and "not confirmed" in last.reason, (
        last.action,
        last.reason,
    )


@pytest.mark.parametrize("lines", MAC_SPLITS, ids=" / ".join)
@pytest.mark.parametrize("how", [in_order, streamed], ids=["in order", "streamed"])
def test_a_split_delete_shortcut_asks_on_macos(lines, how):
    asks_last(asyncio.run(how(gate(), lines)))


@pytest.mark.parametrize("lines", PC_SPLITS, ids=" / ".join)
@pytest.mark.parametrize("platform", ["windows", "linux"])
@pytest.mark.parametrize("how", [in_order, streamed], ids=["in order", "streamed"])
def test_a_split_shift_delete_asks_on_windows_and_linux(monkeypatch, lines, platform, how):
    as_brain_host(monkeypatch, platform)  # the brain on the same machine reads its key names
    asks_last(asyncio.run(how(gate(platform), lines)))


# ------------------------------------------------ risk check on held keys
def test_holding_a_key_that_is_not_a_modifier_gets_a_risk_check():
    async def go():
        decider = FakeDecider({"risk": 4})
        g = SafetyGate(decider, live=True, platform="macos")
        for line in ("hold cmd", "hold shift", "hold up", "release all"):
            assert (await g.check(parse_line(line))).action == "allow"
        assert decider.calls == []
        held = await g.check(parse_line("hold delete"), None, "Task: clear the list")  # nothing else held
        return decider.calls, held

    calls, held = asyncio.run(go())
    assert calls and held.action == "deny" and "not confirmed" in held.reason


# ------------------------------------------------ the client's held keys (WireGate)
def wire_check(reported, lines, confirmations=True, platform="macos"):
    """The app-client gate, its own held set empty (cleared on Paused or
    Listening, or a new connection) while the client reports `reported`."""

    async def go():
        s = Session(Config(decider="fake", confirmations=confirmations))
        try:
            s.mode = "background"
            s.platform = platform
            s.cmd_id = "c_test"
            s.state["held"] = reported
            g = WireGate(s, FakeDecider({"risk": 0}))
            asked = []

            async def confirm(cmd, verdict):
                asked.append((cmd.raw, verdict.reason))
                return False

            g.confirm = confirm
            return [await g.check(parse_line(line)) for line in lines], asked
        finally:
            s.tasks.close()

    return asyncio.run(go())


@pytest.mark.parametrize(
    "platform, reported",
    [
        ("macos", ["cmd"]),
        ("macos", ["rightcmd"]),
        ("macos", ["shift", "cmd"]),
        ("windows", ["shift"]),  # Shift+Delete deletes for good on Windows
        ("windows", ["rightshift"]),
        ("windows", ["control", "shift"]),
    ],
)
def test_a_key_the_client_reports_held_counts_for_the_gate(monkeypatch, platform, reported):
    # Platform's desync: a reconnect with the modifier still down.
    as_brain_host(monkeypatch, platform)
    verdicts, asked = wire_check(reported, ["press delete"], platform=platform)
    assert verdicts[0].action == "deny" and verdicts[0].reason.startswith("deletes:")
    assert asked and asked[0][0] == "press delete"


def test_a_reported_mouse_button_makes_release_all_a_checked_release():
    s = Session(Config(decider="fake"))
    try:
        s.platform = "macos"
        s.state["held"] = ["mouse_left"]
        g = WireGate(s, FakeDecider({"risk": 0}))
        assert g.mouse_held() and g.needs_risk_check(parse_line("release all"))
    finally:
        s.tasks.close()


def test_nothing_reported_and_nothing_held_leaves_a_plain_delete():
    verdicts, asked = wire_check([], ["press delete"])
    assert verdicts[0].action == "allow" and asked == []


@pytest.mark.parametrize("platform, reported", [("macos", "cmd"), ("windows", "shift")])
def test_an_unreadable_held_report_fails_closed(monkeypatch, platform, reported):
    as_brain_host(monkeypatch, platform)
    verdicts, asked = wire_check(reported, ["press delete"], platform=platform)
    assert verdicts[0].action == "deny"


# ------------------------------------------------ controls
@pytest.mark.parametrize("release", ["release cmd", "release all"])
def test_letting_go_of_cmd_first_leaves_a_plain_delete(release):
    verdicts = asyncio.run(in_order(gate(), ["hold cmd", release, "press delete"]))
    assert [v.action for v in verdicts] == ["allow", "allow", "allow"]


@pytest.mark.parametrize("platform, modifier", [("macos", "cmd"), ("windows", "shift")])
def test_a_declined_hold_is_not_held(monkeypatch, platform, modifier):
    as_brain_host(monkeypatch, platform)

    async def go():
        g = gate(platform)
        await g.check(parse_line("hold delete"))
        declined = await g.check(parse_line(f"hold {modifier}"))  # asks (it joins delete), nobody confirms
        return declined, g.held, await g.check(parse_line("release delete"))

    declined, held, _ = asyncio.run(go())
    assert declined.action == "deny" and modifier not in held


@pytest.mark.parametrize(
    "platform, modifier, named",
    [("macos", "cmd", "deletes: cmd+delete"), ("windows", "shift", "deletes: forwarddelete+shift")],
)
def test_confirmations_off_allows_and_names_the_shortcut(monkeypatch, platform, modifier, named):
    as_brain_host(monkeypatch, platform)
    verdicts = asyncio.run(in_order(gate(platform, confirmations=False), [f"hold {modifier}", "press delete"]))
    assert verdicts[-1].action == "allow"
    assert verdicts[-1].reason == f"{named} (confirmations off)"


@pytest.mark.parametrize("lines", [["hold cmd", "press t"], ["hold shift", "press delete"], ["hold cmd", "hold up"]])
def test_held_keys_that_make_no_delete_shortcut_do_not_ask(lines):
    assert [v.action for v in asyncio.run(in_order(gate(), lines))] == ["allow"] * len(lines)
