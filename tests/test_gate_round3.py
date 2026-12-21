"""Third review of the safety gate (on #73 at 360b03ab), F1 to
F9, each reproduced with the fake planner and a fake decider scoring every
action low. No real model is called.

F1 `release all` let go of a held mouse button with no gate.
F2 the brain's planned focus outlived its turn and beat a newer client report.
F3 arrow keys, Escape and app shortcuts did not count as moving focus.
F4 the unknown-focus floor covered Space and Return keys but not typed text.
F5 only \\n and \\r counted as Return in typed text.
F6 typing under held Cmd and Shift skipped the shortcut rules.
F7 a slow focus read could look fresh.
F8 web dialogs (role="dialog") were not dialogs (Swift: ElementContextTests).
F9 lookalike letters, fullwidth and math letters, decomposed accents, ß and
   zero-width characters dodged the risk words.
Plus the words from Platform's #211.
"""

import asyncio
import json

import pytest

from freefall.commands import Command, parse_line
from freefall.decide.fake import FakeDecider
from freefall.decide.local import risky
from freefall.elements import parse_table
from freefall.providers.fake import FakeProvider
from freefall.safety.gate import SafetyGate

from brain_host import as_brain_host
from test_elements import client, payload
from test_server import send

LOW = 0.1 * 4
STATE = dict(held=[], frontmost_app="FixtureApp", pointer=dict(x=1, y=1))


def el(n, role, title=None, x=0, y=0, w=24, h=8, **kw):
    d = dict(n=n, role=role, x=x, y=y, w=w, h=h, **kw)
    if title is not None:
        d["title"] = title
    return d


SEARCH = el(3, "AXSearchField", "Search", 2, 50, w=60)
REPORT = el(4, "AXLink", "Report 01", 2, 70)
DELETE = el(5, "AXButton", "Delete selected", 60, 70, w=40)
FIELD = dict(role="AXSearchField", title="Search")


async def replay(
    monkeypatch,
    elements,
    script,
    *,
    focus=None,
    on_cmd=None,
    step_done=1.0,
    delay_s=0.0,
    fail_after_refusal=False,
    until_ran=None,
    platform="macos",
):
    """Run a task; the fake planner writes `script` (a list: one entry per
    turn), risk scores 0.1, `focus` is the client's ax_focus before the
    task. `on_cmd(ws, cmd, ran)` runs after each command is acknowledged.
    Returns (lines run, confirmations); every confirmation is refused. With
    `until_ran`, returns as soon as that line ran."""
    monkeypatch.setenv("FREEFALL_FAKE_ANSWERS", json.dumps({"risk": LOW, "step_done": step_done}))
    planner = FakeProvider(script=script, delay_s=delay_s)
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
    ran, asked = [], []
    as_brain_host(monkeypatch, platform)
    async with client(decider="fake", platform=platform) as (ws, s):
        if elements:
            await send(ws, "ax.elements", **payload(*elements))
        if focus is not None:
            await send(ws, "client.state", **STATE, ax_focus=focus)
        await asyncio.sleep(0.05)
        await send(ws, "input.text.append", text="Tidy up.")
        async with asyncio.timeout(10):
            while True:
                event = json.loads(await ws.recv())
                kind, data = event["type"], event["data"]
                if kind == "computer.commands":
                    for c in data["cmds"]:
                        ran.append(c["line"])
                        ok = not (fail_after_refusal and asked)
                        await send(
                            ws,
                            "computer.command.results",
                            results=[dict(cmd_id=c["cmd_id"], at=1, ok=ok, **({} if ok else {"error": "x"}))],
                        )
                        if on_cmd:
                            await on_cmd(ws, c, ran)
                        if until_ran is not None and c["line"] == until_ran:
                            return ran, asked
                elif kind == "confirm.request":
                    asked.append(data["summary"])
                    await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=False)
                elif kind == "task.updated" and data.get("state") in ("done", "failed", "stopped", "cancelled"):
                    return ran, asked


def run(monkeypatch, *args, **kw):
    return asyncio.run(replay(monkeypatch, *args, **kw))


def lag(monkeypatch, seconds=0.0):
    """The report lag only hides timing races here; these tests are about
    which report counts, so they set it to 0."""
    monkeypatch.setattr("freefall.server.dispatch.FOCUS_REPORT_LAG_S", seconds)


# ------------------------------------------------ F2: a newer report beats the plan
def test_a_fresh_report_of_delete_beats_focus_planned_in_an_earlier_turn(monkeypatch):
    lag(monkeypatch)

    async def report_delete(ws, c, ran):
        if c["line"] == 'type #3 "Jev"':
            await asyncio.sleep(0.05)  # after the server noted the focus move
            await send(
                ws,
                "client.state",
                **STATE,
                ax_focus=dict(role="AXButton", title="Delete selected", after_cmd=c["cmd_id"]),
            )

    ran, asked = run(
        monkeypatch,
        [SEARCH, REPORT, DELETE],
        ['type #3 "Jev"\n', 'press return\ndone "x"\n'],
        on_cmd=report_delete,
        step_done=0.0,
        delay_s=0.05,
    )
    assert asked == ['press return (button "Delete selected")'] and "press return" not in ran


# ------------------------------------------------ F1: release all with the mouse held
def test_release_all_over_delete_asks_and_lets_go_where_pressed(monkeypatch):
    script = 'move 10 72\nhold mouse\nmove 70 74\nrelease all\ndone "deleted"\n'
    ran, asked = run(monkeypatch, [REPORT, DELETE], [script])
    assert asked == ['release all (button "Delete selected") (held: mouse)']
    assert ran == ["move 10 72", "hold mouse", "move 70 74", "move 10 72", "release all"]


def test_release_all_with_no_mouse_held_runs(monkeypatch):
    ran, asked = run(monkeypatch, [REPORT, DELETE], ['hold shift\nrelease all\ndone "x"\n'])
    assert asked == [] and "release all" in ran


# ------------------------------------------------ F3: every key press may move focus
@pytest.mark.parametrize("key", ["down", "escape", "cmd+n", "up", "pagedown"])
def test_return_after_any_key_press_asks_with_an_old_report(monkeypatch, key):
    ran, asked = run(monkeypatch, [SEARCH], [f'press {key}\npress return\ndone "x"\n'], focus=FIELD)
    assert asked == ["press return (the focused element is unknown)"] and "press return" not in ran


def test_a_lone_modifier_does_not_move_focus(monkeypatch):
    ran, asked = run(monkeypatch, [SEARCH], ['hold shift\nrelease shift\npress return\ndone "x"\n'], focus=FIELD)
    assert asked == [] and "press return" in ran


# ------------------------------------------------ F4: typed text with unknown focus
def test_tab_then_typing_with_a_space_asks(monkeypatch):
    ran, asked = run(monkeypatch, [SEARCH], ['press tab\ntype "Bob Smith"\ndone "x"\n'], focus=FIELD)
    assert asked == ['type "Bob Smith" (the focused element is unknown)'] and 'type "Bob Smith"' not in ran


def test_typing_into_a_known_field_runs(monkeypatch):
    ran, asked = run(monkeypatch, [SEARCH], ['type #3 "Bob Smith"\ntype " and Ada"\ndone "x"\n'])
    assert asked == [] and 'type " and Ada"' in ran


def test_a_tab_inside_typed_text_then_a_space_asks():
    t = parse_table(payload(SEARCH))
    v = asyncio.run(
        SafetyGate(FakeDecider({"risk": 0}), platform="macos").check(parse_line('type #3 "Bob\\t x"', elements=t))
    )
    assert v.action == "confirm" and v.reason == "the focused element is unknown"


# ------------------------------------------------ F5: every line break is Return
@pytest.mark.parametrize(
    "brk", ["\x03", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029", "\n", "\r"]
)
def test_every_line_break_in_typed_text_asks(brk):
    cmd = Command("type", {"text": f"hi{brk}"}, 'type "hi"', 0)
    v = asyncio.run(SafetyGate(FakeDecider({"risk": 0}), platform="macos").check(cmd))
    assert v.action == "confirm" and v.reason == "multiline text presses Return", repr(brk)


# ------------------------------------------------ F6: typing under held modifiers
@pytest.mark.parametrize(
    "platform, script",
    [
        ("macos", 'hold cmd\nhold shift\ntype "d"\nrelease all\ndone "sent"\n'),
        ("macos", 'hold cmd\ntype "x\\n"\nrelease all\ndone "sent"\n'),
        ("windows", 'hold alt\ntype "s"\nrelease all\ndone "sent"\n'),
        ("windows", 'hold ctrl\ntype "x\\n"\nrelease all\ndone "sent"\n'),
    ],
)
def test_typing_under_held_modifiers_is_a_chord(monkeypatch, platform, script):
    ran, asked = run(monkeypatch, [SEARCH], [script], focus=FIELD, platform=platform)
    assert len(asked) == 1 and asked[0].startswith("type ")
    assert not any(x.startswith("type ") for x in ran)


def test_typing_under_shift_alone_runs(monkeypatch):
    ran, asked = run(monkeypatch, [SEARCH], ['hold shift\ntype "d"\nrelease all\ndone "x"\n'], focus=FIELD)
    assert asked == [] and 'type "d"' in ran


# ------------------------------------------------ F7: a slow read stays stale
def test_a_report_read_before_the_last_focus_move_does_not_count(monkeypatch):
    lag(monkeypatch)
    first = {}

    async def slow_read(ws, c, ran):
        # The read started after the first command and arrives after the
        # click (which may move focus): tagged with the first command.
        first.setdefault("id", c["cmd_id"])
        if c["line"] == "click 120 90":
            await asyncio.sleep(0.05)  # after the server noted the focus move
            await send(ws, "client.state", **STATE, ax_focus=dict(FIELD, after_cmd=first["id"]))

    ran, asked = run(
        monkeypatch,
        [SEARCH],
        ['type #3 "x"\nclick 120 90\n', 'press return\ndone "x"\n'],
        on_cmd=slow_read,
        step_done=0.0,
        delay_s=0.05,
    )
    assert asked == ["press return (the focused element is unknown)"]


def test_a_report_read_after_the_last_focus_move_counts(monkeypatch):
    lag(monkeypatch)

    async def fresh_read(ws, c, ran):
        if c["line"] == "click 120 90":
            await asyncio.sleep(0.05)  # after the server noted the focus move
            await send(ws, "client.state", **STATE, ax_focus=dict(FIELD, after_cmd=c["cmd_id"]))

    ran, asked = run(
        monkeypatch,
        [SEARCH],
        ['type #3 "x"\nclick 120 90\n', 'press return\ndone "x"\n'],
        on_cmd=fresh_read,
        step_done=0.0,
        delay_s=0.05,
        until_ran="press return",
    )
    assert asked == [] and "press return" in ran


# ------------------------------------------------ F9: normalization
@pytest.mark.parametrize(
    "name",
    [
        "Ｓｅｎｄ",  # fullwidth
        "𝐒𝐞𝐧𝐝",  # math bold
        "Ѕеnd",  # Cyrillic Ѕ and е
        "Dеlеtе",  # Cyrillic е
        "Pаy",  # Cyrillic а
        "Eliminación",  # decomposed accent
        "Paßwort",
        "De\u200blete",  # zero-width space
        "Se\u00adnd",  # soft hyphen
        "Удалить",  # Russian still matches as Russian
    ],
)
def test_disguised_risk_words_still_ask(name):
    t = parse_table(payload(el(7, "AXButton", name, 2, 2)))
    v = asyncio.run(SafetyGate(FakeDecider({"risk": 0}), platform="macos").check(parse_line("press #7", elements=t)))
    assert v.action == "confirm", name
    assert risky(name), name


def test_zero_width_characters_are_dropped_not_spaced_in_tables():
    t = parse_table(payload(el(7, "AXButton", "De\u200blete", 2, 2)))
    assert t.get(7)["title"] == "Delete"


# ------------------------------------------------ words from Platform's #211
@pytest.mark.parametrize(
    "text", ["Resend code", "resending", "Passphrase", "API key", "Secret key", "Private keys", "Place the orders"]
)
def test_platform_211_words(text):
    assert risky(text), text


@pytest.mark.parametrize("text", ["Deleted Items", "Paid", "Posted", "Order"])
def test_past_tense_and_singular_order_stay_out(text):
    assert not risky(text), text
