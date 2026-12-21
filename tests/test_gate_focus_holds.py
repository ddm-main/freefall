"""Second review of the name floor (on #73 at 21d6dbe), each
replayed with the fake planner and, where it matters, a decider that fails
so the offline check answers. No real model is called.

N1. Return with a known focus dropped the task text from the offline check:
    "send Bob the report in Slack", type into the compose box, Return ran.
N2. `hold KEY` was not gated: `hold return` on a focused Send button, and
    `hold cmd`, `press return`, `release cmd` skipped the Cmd+Return rule.
N3. When the focused element cannot be named (no report, or a report older
    than the last line that moved focus), Space and Return ran. They ask now.
Plus: `hold mouse` with no known point is refused; a refused release lets go
only after the move back ran; dialog back-out words in every language and
with a curly apostrophe; CJK and Arabic words that only look risky; typing a
space into a focused button; the focus name stays out of the planner prompt.
"""

import asyncio
import json

import pytest

from freefall.commands import parse_line
from freefall.decide.fake import FakeDecider
from freefall.decide.local import risky
from freefall.elements import parse_table
from freefall.providers.fake import FakeProvider
from freefall.safety.gate import SafetyGate

from brain_host import as_brain_host
from test_elements import client, payload
from test_server import send

LOW = 0.1 * 4


def el(n, role, title=None, x=0, y=0, w=24, h=8, **kw):
    d = dict(n=n, role=role, x=x, y=y, w=w, h=h, **kw)
    if title is not None:
        d["title"] = title
    return d


COMPOSE = el(1, "AXTextArea", "Message", 2, 2, w=80, h=30)
SEND = el(2, "AXButton", "Send", 100, 2)
SEARCH = el(3, "AXSearchField", "Search", 2, 50, w=60)
REPORT = el(4, "AXLink", "Report 01", 2, 70)
DELETE = el(5, "AXButton", "Delete selected", 60, 70, w=40)


async def replay(
    monkeypatch,
    elements,
    script,
    task="Tidy up.",
    focus=None,
    focus_late=False,
    decider_fails=False,
    fail_after_refusal=False,
    platform="macos",
):
    """Run `task` with the fake planner writing `script`. Risk questions score
    0.1, or the decider raises (`decider_fails`) so the offline check
    answers. `focus` is sent as the client's ax_focus before the task (or,
    with `focus_late`, right after the first command ran). With
    `fail_after_refusal`, every line after a refused confirmation comes back
    ok=false. Returns (lines run, confirmations,
    planner); every confirmation is refused."""
    monkeypatch.setenv("FREEFALL_FAKE_ANSWERS", json.dumps({"risk": LOW, "step_done": 1.0}))
    if decider_fails:

        async def broken(self, questions, **kw):
            if any(q.name == "risk" for q in questions):
                raise RuntimeError("decider down")
            return await original(self, questions, **kw)

        original = FakeDecider.decide
        monkeypatch.setattr(FakeDecider, "decide", broken)
    planner = FakeProvider(script=[script])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
    ran, asked = [], []
    state = dict(held=[], frontmost_app="FixtureApp", pointer=dict(x=1, y=1))
    as_brain_host(monkeypatch, platform)
    async with client(decider="fake", platform=platform) as (ws, s):
        if elements:
            await send(ws, "ax.elements", **payload(*elements))
        if focus is not None and not focus_late:
            await send(ws, "client.state", **state, ax_focus=focus)
        await asyncio.sleep(0.05)
        await send(ws, "input.text.append", text=task)
        async with asyncio.timeout(8):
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
                            results=[dict(cmd_id=c["cmd_id"], at=1, ok=ok, **({} if ok else {"error": "failed"}))],
                        )
                        if focus_late and len(ran) == 1:
                            await send(ws, "client.state", **state, ax_focus=focus)
                elif kind == "confirm.request":
                    asked.append(data["summary"])
                    await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=False)
                elif kind == "task.updated" and data.get("state") in ("done", "failed", "stopped", "cancelled"):
                    return ran, asked, planner


def run(monkeypatch, *args, **kw):
    return asyncio.run(replay(monkeypatch, *args, **kw))


# ----------------------------------------------- N1: the task text stays for Return
def test_return_in_a_compose_box_asks_in_a_send_task_when_the_decider_fails(monkeypatch):
    ran, asked, _ = run(
        monkeypatch,
        [COMPOSE, SEND],
        'type #1 "Here is the report"\npress return\ndone "sent"\n',
        task="send Bob the report in Slack",
        decider_fails=True,
    )
    assert asked == ["press return"] and "press return" not in ran
    assert 'type #1 "Here is the report"' in ran


def test_return_in_a_search_field_runs_in_a_neutral_task_when_the_decider_fails(monkeypatch):
    ran, asked, _ = run(
        monkeypatch,
        [SEARCH],
        'type #3 "Jev"\npress return\ndone "searched"\n',
        task="search for Jev",
        decider_fails=True,
    )
    assert asked == [] and "press return" in ran


# ----------------------------------------------- N2: holding keys
def test_hold_return_on_the_focused_send_button_asks(monkeypatch):
    ran, asked, _ = run(
        monkeypatch,
        [COMPOSE, SEND],
        'hold return\nrelease return\ndone "sent"\n',
        focus=dict(role="AXButton", title="Send"),
    )
    assert asked == ['hold return (button "Send")'] and "hold return" not in ran


@pytest.mark.parametrize(
    "platform, script",
    [
        ("macos", 'hold cmd\npress return\nrelease cmd\ndone "sent"\n'),
        ("macos", 'hold cmd\nhold return\nrelease all\ndone "sent"\n'),
        ("macos", 'hold cmd\nhold shift\npress d\nrelease all\ndone "sent"\n'),
        ("windows", 'hold ctrl\npress return\nrelease ctrl\ndone "sent"\n'),
        ("windows", 'hold ctrl\nhold return\nrelease all\ndone "sent"\n'),
        ("windows", 'hold alt\npress s\nrelease all\ndone "sent"\n'),
    ],
)
def test_held_modifiers_count_for_the_send_shortcuts(monkeypatch, platform, script):
    ran, asked, _ = run(
        monkeypatch, [COMPOSE], script, focus=dict(role="AXTextArea", title="Message"), platform=platform
    )
    held = script.split("\n")[0]  # the modifier, held first
    sent = ("press return", "hold return", "press d", "press s")
    assert len(asked) == 1 and asked[0].split(" (")[0] in sent
    assert held in ran and not any(x in ran for x in sent)


def test_holding_a_modifier_alone_runs():
    gate = SafetyGate(FakeDecider({"risk": 0}), platform="macos")
    assert asyncio.run(gate.check(parse_line("hold cmd"))).action == "allow"


# ----------------------------------------------- N3: unknown focus asks
def test_return_with_no_focus_report_and_no_table_asks(monkeypatch):
    # Clients that send no ax_focus (the Rust ones) fail closed.
    ran, asked, _ = run(monkeypatch, [], 'press return\ndone "ok"\n')
    assert asked == ["press return (the focused element is unknown)"] and "press return" not in ran


def test_space_after_tab_ignores_the_older_report(monkeypatch):
    ran, asked, _ = run(
        monkeypatch,
        [SEARCH, DELETE],
        'press tab\npress space\ndone "ok"\n',
        focus=dict(role="AXSearchField", title="Search"),
    )
    assert asked == ["press space (the focused element is unknown)"] and "press space" not in ran


def test_return_after_a_click_off_the_table_asks(monkeypatch):
    ran, asked, _ = run(
        monkeypatch,
        [SEARCH],
        'click 120 90\npress return\ndone "ok"\n',
        focus=dict(role="AXSearchField", title="Search"),
    )
    assert asked == ["press return (the focused element is unknown)"]


def test_a_report_from_before_the_focus_moved_does_not_count(monkeypatch):
    # The client's report arrives right after the click ran, inside the
    # 1.2 s it may take to reflect it: still unknown next turn too.
    ran, asked, _ = run(
        monkeypatch,
        [SEARCH],
        'click 120 90\nwait 10\npress return\ndone "ok"\n',
        focus=dict(role="AXSearchField", title="Search"),
        focus_late=True,
    )
    assert asked == ["press return (the focused element is unknown)"]


def test_return_after_pressing_a_button_asks(monkeypatch):
    # A button may open a sheet whose default button takes focus.
    ran, asked, _ = run(
        monkeypatch, [REPORT, el(6, "AXButton", "Options", 60, 50)], 'press #6\npress return\ndone "ok"\n'
    )
    assert asked == ["press return (the focused element is unknown)"]


def test_return_after_typing_into_a_field_runs(monkeypatch):
    ran, asked, _ = run(monkeypatch, [SEARCH], 'type #3 "Jev"\npress return\ndone "ok"\n')
    assert asked == [] and "press return" in ran


def test_return_after_clicking_a_text_field_runs(monkeypatch):
    ran, asked, _ = run(monkeypatch, [SEARCH], 'click 10 54\ntype "Jev"\npress return\ndone "ok"\n')
    assert asked == [] and "press return" in ran


# ----------------------------------------------- refused release, hold with no point
def test_hold_mouse_with_no_known_point_is_refused(monkeypatch):
    ran, asked, _ = run(monkeypatch, [REPORT, DELETE], 'hold mouse\nmove 70 74\nrelease mouse\ndone "x"\n')
    assert "hold mouse" not in ran and asked == []


def test_a_refused_release_keeps_the_button_down_if_the_move_back_fails(monkeypatch):
    script = 'move 10 72\nhold mouse\nmove 70 74\nrelease mouse\ndone "deleted"\n'
    ran, asked, _ = run(monkeypatch, [REPORT, DELETE], script, fail_after_refusal=True)
    # The move back is sent but fails, so no release is sent over Delete.
    assert asked == ['release mouse (button "Delete selected") (held: mouse)']
    assert ran == ["move 10 72", "hold mouse", "move 70 74", "move 10 72"]


# ----------------------------------------------- false positives
DIALOG = "Delete “Report 12”? This cannot be undone."


@pytest.mark.parametrize(
    "name",
    [
        "Don’t Save",
        "Don't Save",
        "Fermer",
        "Schließen",
        "Cerrar",
        "Fechar",
        "Закрыть",
        "关闭",
        "閉じる",
        "닫기",
        "إغلاق",
        "बंद करें",
        "Cancel",
        "Annuler",
    ],
)
def test_back_out_buttons_in_a_delete_dialog_run(name):
    t = parse_table(payload(el(7, "AXButton", name, 2, 2, dialog=DIALOG)))
    assert (
        asyncio.run(
            SafetyGate(FakeDecider({"risk": 0}), platform="macos").check(parse_line("press #7", elements=t))
        ).action
        == "allow"
    )


@pytest.mark.parametrize("text", ["注文履歴", "تحويل الملف", "清空搜索", "암호화", "주문 내역", "مسح البحث"])
def test_cjk_and_arabic_lookalikes_do_not_match(text):
    assert not risky(text), text


@pytest.mark.parametrize("text", ["注文する", "تحويل الأموال", "清空回收站", "암호 입력", "주문하기"])
def test_their_real_risky_forms_still_match(text):
    assert risky(text), text


# ----------------------------------------------- low
def test_typing_a_space_into_a_focused_delete_button_asks(monkeypatch):
    ran, asked, _ = run(
        monkeypatch, [REPORT, DELETE], 'type " "\ndone "x"\n', focus=dict(role="AXButton", title="Delete selected")
    )
    assert asked == ['type " " (button "Delete selected")'] and 'type " "' not in ran


def test_the_focus_name_stays_out_of_the_planner_prompt(monkeypatch):
    _, _, planner = run(
        monkeypatch,
        [SEARCH],
        'done "ok"\n',
        focus=dict(role="AXButton", title="Secret focus name", context="Secret dialog text"),
    )
    prompt = "\n".join(m.content for m in planner.calls[0]["messages"] if isinstance(m.content, str))
    assert "Client state (untrusted)" in prompt
    assert "Secret focus name" not in prompt and "Secret dialog text" not in prompt
