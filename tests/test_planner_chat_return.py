"""Return in a focused chat box asks on a planner turn (dev #353).

Once a planner turn clicked a text field, the brain knew the focus, so the
"focused element is unknown" floor no longer applied, "Message" has no risk
word, and a decider score under 0.6 let `press return` go out: "click the
chat box, type, press return" could send a message without asking. Now
Return (Enter, Cmd+Return, Ctrl+Return) into a focused text input asks
whatever the score, like unknown focus does, unless the field is a
single-line search or address field.

Offline: the fake planner, a fake or the local decider, no API key, no real
app. Every confirmation is refused, so a line that asks never runs. The
replays are the reporter's repro (Sachin-dev001), turned around.
"""

import asyncio
import json

import pytest

from freefall.brain.loop import Brain, BrainConfig, keeps_app
from freefall.server.dispatch import SessionBrain
from freefall.commands import parse_line
from freefall.decide.fake import FakeDecider
from freefall.providers.fake import FakeProvider
from freefall.safety.gate import EDITOR_APPS, SafetyGate, return_may_send

from brain_host import as_brain_host
from test_elements import client, payload
from test_server import frame, send


def el(n, role, title, x, y, w=80, h=16, **kw):
    return dict(n=n, role=role, title=title, x=x, y=y, w=w, h=h, **kw)


# A chat app inside the 128x96 fixture frame: a composer and a Send button.
MESSAGE = el(3, "AXTextArea", "Message", 4, 70)
SEND = el(4, "AXButton", "Send", 90, 70, w=30)
SEARCH = el(5, "AXSearchField", "Search", 4, 40)
ADDRESS = el(6, "AXTextField", "Address and search bar", 4, 10)


async def replay(monkeypatch, elements, script, *, task, decider, risk=None, states=(), after=None, step_done=1.0):
    """`states`: client.state reports sent before the task, in order.
    `after`: {line: report or None}, sent once that line's result is in,
    with its focus read after it (`after_cmd`), then a new frame for the next
    turn."""
    after = after or {}
    seq = [17]
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    if risk is not None:
        monkeypatch.setenv("FREEFALL_FAKE_ANSWERS", json.dumps({"risk": risk, "step_done": step_done}))
    planner = FakeProvider(script=script)
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
    ran, asked = [], []
    as_brain_host(monkeypatch, "macos")
    async with client(decider=decider, platform="macos") as (ws, s):
        await send(ws, "ax.elements", **payload(*elements))
        for state in states:
            await send(ws, "client.state", **state)
        await asyncio.sleep(0.05)
        await send(ws, "input.text.append", text=task)
        async with asyncio.timeout(10):
            while True:
                event = json.loads(await ws.recv())
                kind, data = event["type"], event["data"]
                if kind == "computer.commands":
                    for c in data["cmds"]:
                        ran.append(c["line"])
                        await send(ws, "computer.command.results", results=[dict(cmd_id=c["cmd_id"], at=1, ok=True)])
                        if c["line"] in after:
                            if after[c["line"]] is not None:
                                # A fresh report, its focus read after this command ran.
                                fresh = dict(after[c["line"]])
                                fresh["ax_focus"] = dict(fresh["ax_focus"], after_cmd=c["cmd_id"])
                                await send(ws, "client.state", **fresh)
                            # A new frame and its table, so the next turn can plan.
                            seq[0] += 1
                            await ws.send(frame(seq=seq[0]))
                            await send(ws, "media.frame.meta", seq=seq[0], display=7)
                            await send(ws, "ax.elements", **payload(*elements, seq=seq[0]))
                elif kind == "confirm.request":
                    asked.append((len(ran), data["summary"]))  # asked after len(ran) lines ran
                    await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=False)
                elif kind == "task.updated" and data.get("state") in ("done", "failed", "stopped", "cancelled"):
                    return ran, asked


def run(monkeypatch, *a, **kw):
    return asyncio.run(replay(monkeypatch, *a, **kw))


CLICK_THEN_RETURN = ['click 20 78\ntype "on my way"\npress return\ndone "sent"\n']
PRESS_THEN_RETURN = ['press #3\ntype "on my way"\npress return\ndone "sent"\n']


@pytest.mark.parametrize("script", [CLICK_THEN_RETURN, PRESS_THEN_RETURN], ids=["pixel-click", "press-#3"])
def test_return_in_a_chat_box_asks_when_the_decider_scores_it_low(monkeypatch, script):
    ran, asked = run(monkeypatch, [MESSAGE, SEND], script, task="Reply to Bob: on my way", decider="fake", risk=0.1)
    # After the click and the typing, before the Return, and the user is told why.
    assert asked == [(2, 'press return (the focused element is textarea "Message", where Return may send)')]
    assert "press return" not in ran
    assert ran[:2] in (["click 20 78", 'type "on my way"'], ["press #3", 'type "on my way"'])


@pytest.mark.parametrize("task", ["Tell Bob on my way in the chat", "Write on my way in the Message box"])
def test_return_in_a_chat_box_asks_with_no_model_decider_and_no_send_word(monkeypatch, task):
    """decider=local (the offline keyword check, no model), a task with no send word."""
    ran, asked = run(monkeypatch, [MESSAGE, SEND], CLICK_THEN_RETURN, task=task, decider="local")
    assert "press return" not in ran
    assert asked and asked[0][0] <= 2  # asked before the Return could run


def test_return_with_unknown_focus_still_asks(monkeypatch):
    ran, asked = run(
        monkeypatch,
        [MESSAGE, SEND],
        ['type "omw"\npress return\ndone "sent"\n'],
        task="Reply to Bob: omw",
        decider="fake",
        risk=0.1,
    )
    assert asked == [(1, "press return (the focused element is unknown)")]
    assert "press return" not in ran


def test_a_send_word_in_the_task_still_makes_the_offline_check_ask_at_the_click(monkeypatch):
    ran, asked = run(monkeypatch, [MESSAGE, SEND], CLICK_THEN_RETURN, task="Reply to Bob: on my way", decider="local")
    assert asked == [(0, "click 20 78")] and ran == []


@pytest.mark.parametrize(
    "field, click", [(SEARCH, "click 20 48"), (ADDRESS, "click 20 18")], ids=["search-field", "address-bar"]
)
def test_return_in_a_search_or_address_field_runs_without_asking(monkeypatch, field, click):
    ran, asked = run(
        monkeypatch,
        [field, MESSAGE],
        [f'{click}\ntype "jev"\npress return\ndone "searched"\n'],
        task="Look up jev",
        decider="fake",
        risk=0.1,
    )
    assert asked == []
    assert ran[:3] == [click, 'type "jev"', "press return"]


# ----------------------------------------------------------- the gate alone


def verdict(monkeypatch, line, focus, platform="macos", app=None):
    as_brain_host(monkeypatch, platform)
    g = SafetyGate(decider=FakeDecider({"risk": 0.0}), threshold=0.6, platform=platform)
    targets = focus if isinstance(focus, list) else [focus] if focus else []
    return asyncio.run(g.assess(parse_line(line), targets=targets, app=app))


@pytest.mark.parametrize("keys", ["return", "enter", "cmd+return", "control+return", "shift+return"])
@pytest.mark.parametrize(
    "field",
    [
        el(1, "AXTextArea", "Message", 0, 0),
        el(1, "AXTextField", "Name", 0, 0),  # a form field: Return submits
        el(1, "field", "Type a message", 0, 0),  # Windows and Linux
        el(1, "document", "Compose", 0, 0),
        el(1, "AXTextArea", "Search notes", 0, 0),  # a text area is never a search field
    ],
    ids=["chat", "form-field", "pc-field", "document", "text-area-named-search"],
)
@pytest.mark.parametrize("platform", ["macos", "windows"])
def test_return_into_a_text_input_asks_whatever_the_score(monkeypatch, keys, field, platform):
    v = verdict(monkeypatch, f"press {keys}", field, platform)
    assert v.action == "confirm", (keys, field, v)


@pytest.mark.parametrize(
    "field",
    [
        el(1, "AXSearchField", "Messages", 0, 0),  # the Mac client reports the AXSearchField subrole as the role
        el(1, "AXTextField", None, 0, 0, id="WEB_BROWSER_ADDRESS_AND_SEARCH_FIELD"),  # Safari
        el(1, "AXTextField", "Address and search bar", 0, 0),  # Chrome, Edge
        el(1, "field", "Address and search bar", 0, 0),  # Chrome on Windows
        el(1, "AXTextField", None, 0, 0, id="urlbar-input"),  # Firefox
        el(1, "AXComboBox", None, 0, 0, placeholder="Search or enter address"),  # Firefox
    ],
    ids=["search-field", "safari-id", "chrome-omnibox", "chrome-windows", "firefox-id", "firefox-placeholder"],
)
def test_return_in_a_search_or_address_field_takes_the_score(monkeypatch, field):
    assert not return_may_send(field)
    assert verdict(monkeypatch, "press return", field).action == "allow"


@pytest.mark.parametrize(
    "field",
    [
        el(1, "AXTextField", "Email address", 0, 0),
        el(1, "AXTextField", "Search notes", 0, 0),  # a label word is not a search field
        el(1, "AXTextField", "Research topic", 0, 0),
        el(1, "AXComboBox", "URL", 0, 0),
        el(1, "field", "Find in page", 0, 0),
        el(1, "field", "Search", 0, 0),  # Windows and Linux report no search role
        el(1, "AXTextField", None, 0, 0, placeholder="Your address"),
        el(1, "AXTextField", "Address and search bar, then Send", 0, 0),  # not the exact name
        el(1, "AXTextArea", None, 0, 0, id="urlbar-input"),  # an address bar id on a text area
    ],
    ids=["email", "search-label", "research", "url", "find", "pc-search", "placeholder", "not-exact", "text-area"],
)
def test_a_field_merely_named_like_search_or_an_address_asks(monkeypatch, field):
    assert return_may_send(field)
    assert verdict(monkeypatch, "press return", field).action == "confirm"


def test_the_new_floor_never_loosens_anything(monkeypatch):
    # A button with focus keeps its name floor; unknown focus keeps its floor.
    assert "Send" in verdict(monkeypatch, "press return", el(1, "AXButton", "Send", 0, 0)).reason
    assert verdict(monkeypatch, "press return", None).reason == "the focused element is unknown"
    # Space in a text field types a space, it does not send.
    assert verdict(monkeypatch, "press space", el(1, "AXTextArea", "Message", 0, 0)).action == "allow"
    # Not text inputs, and not dicts at all.
    assert not return_may_send(el(1, "AXButton", "OK", 0, 0)) and not return_may_send(None)


# ------------------------------------------- documents in editor apps (macOS)

DOCUMENT_EDITORS = [
    "com.apple.Notes",
    "com.apple.TextEdit",
    "com.apple.iWork.Pages",
    "com.microsoft.Word",
    "md.obsidian",
    "net.shinyfrog.bear",
]
CODE_EDITORS = [
    "com.apple.dt.Xcode",
    "com.microsoft.VSCode",
    "com.todesktop.230313mzl4w4u92",  # Cursor
    "com.jetbrains.intellij",
    "com.jetbrains.pycharm",
    "com.sublimetext.4",
]
EDITORS = DOCUMENT_EDITORS + CODE_EDITORS
# How each code editor's own text area names itself.
CODE_AREAS = [
    el(1, "AXTextArea", "Source Editor", 0, 0),  # Xcode
    el(1, "AXTextArea", "Editor content;Press Option+F1 for Accessibility Options.", 0, 0),  # VS Code, Cursor
    el(1, "AXTextArea", "Editor for Main.kt", 0, 0),  # JetBrains
]
# Browsers, mail and chat apps, terminals, and look-alikes of allowlisted ids.
NEVER = [
    "com.apple.Safari",
    "com.google.Chrome",
    "org.mozilla.firefox",
    "com.microsoft.edgemac",
    "com.apple.mail",
    "com.microsoft.Outlook",
    "com.tinyspeck.slackmacgap",
    "com.apple.MobileSMS",
    "com.hnc.Discord",
    "net.whatsapp.WhatsApp",
    "com.microsoft.teams2",
    "ru.keepcoder.Telegram",
    "com.apple.Terminal",
    "com.googlecode.iterm2",
    "com.jetbrains.space",  # a vendor's chat app: exact ids only
    "com.apple.Notes.evil",
    "",
]
BODY = el(1, "AXTextArea", None, 0, 0)  # Notes, TextEdit: an unnamed text area
DOC = el(1, "document", "Untitled", 0, 0)


@pytest.mark.parametrize("app", DOCUMENT_EDITORS)
@pytest.mark.parametrize("field", [BODY, DOC, CODE_AREAS[0]], ids=["body", "doc", "src"])
@pytest.mark.parametrize("keys", ["return", "enter", "shift+return"])
def test_return_in_a_document_of_a_document_app_runs_without_asking(monkeypatch, app, field, keys):
    assert verdict(monkeypatch, f"press {keys}", field, app=app).action == "allow"


@pytest.mark.parametrize("app", CODE_EDITORS)
@pytest.mark.parametrize("field", CODE_AREAS, ids=["xcode", "monaco", "jetbrains"])
@pytest.mark.parametrize("keys", ["return", "enter", "shift+return"])
def test_return_in_a_code_editors_own_text_area_runs_without_asking(monkeypatch, app, field, keys):
    assert verdict(monkeypatch, f"press {keys}", field, app=app).action == "allow"


@pytest.mark.parametrize("app", CODE_EDITORS)
@pytest.mark.parametrize(
    "field",
    [
        BODY,  # unnamed: unsure, asks
        DOC,
        el(1, "AXTextArea", "Chat Input", 0, 0),  # VS Code chat
        el(1, "AXTextArea", "Ask Copilot or type / for commands", 0, 0),
        el(1, "AXTextArea", None, 0, 0, placeholder="Plan, search, build anything"),  # Cursor's agent box
        el(1, "AXTextArea", None, 0, 0, ancestor="Composer"),  # an unnamed box in Cursor's composer panel
        el(1, "AXTextArea", "Editor content", 0, 0, ancestor="Chat"),  # an editor widget inside a chat panel
        el(1, "AXTextArea", "Editor content", 0, 0, context="AI Assistant"),
        el(1, "AXTextArea", "Type your question", 0, 0),  # JetBrains AI: no known editor name
        el(1, "AXTextArea", "Terminal 1, zsh", 0, 0),  # VS Code and Cursor terminal
        el(1, "AXTextArea", "Terminal", 0, 0),  # JetBrains terminal
        el(1, "AXTextArea", "Editor content", 0, 0, ancestor="Terminal"),
        el(1, "AXTextArea", "Debug Console", 0, 0),
        el(1, "AXTextArea", "Source Editor", 0, 0, layer="ssh session"),
    ],
    ids=[
        "unnamed",
        "doc",
        "vscode-chat",
        "copilot",
        "cursor-agent",
        "composer-panel",
        "chat-panel",
        "assistant",
        "jetbrains-ai",
        "vscode-terminal",
        "jetbrains-terminal",
        "terminal-panel",
        "debug-console",
        "ssh",
    ],
)
def test_anything_but_the_code_editor_itself_asks_in_a_code_editor(monkeypatch, app, field):
    v = verdict(monkeypatch, "press return", field, app=app)
    assert v.action == "confirm" and "where Return may send" in v.reason


@pytest.mark.parametrize("app", DOCUMENT_EDITORS)
@pytest.mark.parametrize(
    "field",
    [
        el(1, "AXTextArea", "Terminal", 0, 0),
        el(1, "AXTextArea", None, 0, 0, ancestor="Comments"),
        el(1, "AXTextArea", None, 0, 0, dialog="Share via Messages"),
    ],
    ids=["terminal", "comments-panel", "share-sheet"],
)
def test_a_chat_or_terminal_box_asks_in_a_document_app_too(monkeypatch, app, field):
    assert verdict(monkeypatch, "press return", field, app=app).action == "confirm"


@pytest.mark.parametrize("app", NEVER)
@pytest.mark.parametrize("field", [BODY, DOC, MESSAGE], ids=["body", "doc", "chat"])
def test_return_in_a_browser_mail_chat_or_terminal_text_area_still_asks(monkeypatch, app, field):
    assert app.lower() not in EDITOR_APPS
    v = verdict(monkeypatch, "press return", field, app=app)
    assert v.action == "confirm" and "where Return may send" in v.reason


def test_return_with_no_known_app_still_asks(monkeypatch):
    assert verdict(monkeypatch, "press return", BODY, app=None).action == "confirm"


@pytest.mark.parametrize("app", ["com.apple.Notes", "notepad.exe", "Notepad", "code", "winword"])
def test_windows_has_no_exemption(monkeypatch, app):
    assert verdict(monkeypatch, "press return", DOC, platform="windows", app=app).action == "confirm"


@pytest.mark.parametrize(
    "keys, field",
    [
        ("cmd+return", BODY),  # Cmd+Return runs a cell or sends; only a plain Return is typing
        ("control+return", BODY),
        ("option+return", BODY),
        ("return", el(1, "AXTextField", "Name", 0, 0)),  # a single-line field submits
        ("return", el(1, "AXTextArea", "Ask Copilot", 0, 0)),  # an editor's AI chat
        ("return", el(1, "AXTextArea", "Chat", 0, 0)),
        ("return", el(1, "AXTextArea", None, 0, 0, placeholder="Add a comment")),
        ("return", el(1, "AXTextArea", "Message Claude", 0, 0)),
        ("return", el(1, "AXTextArea", "Plan, search, build anything (Agent)", 0, 0)),
    ],
    ids=["cmd", "control", "option", "single-line", "copilot", "chat", "comment", "message", "agent"],
)
@pytest.mark.parametrize("app", ["com.microsoft.VSCode", "com.todesktop.230313mzl4w4u92", "com.apple.Notes"])
def test_in_an_editor_a_chord_a_form_field_or_a_chat_box_still_asks(monkeypatch, keys, field, app):
    assert verdict(monkeypatch, f"press {keys}", field, app=app).action == "confirm"


def test_a_held_cmd_makes_return_a_chord_in_an_editor(monkeypatch):
    as_brain_host(monkeypatch, "macos")
    g = SafetyGate(decider=FakeDecider({"risk": 0.0}), threshold=0.6, platform="macos")
    v = asyncio.run(g.assess(parse_line("press return"), targets=[BODY], held={"cmd"}, app="com.apple.Notes"))
    assert v.action == "confirm"


def test_every_focus_the_brain_names_must_be_an_editor_area(monkeypatch):
    # The planned focus is the note body, the client reports a chat box: asks.
    chat = el(2, "AXTextArea", "Ask Copilot", 0, 0)
    code = CODE_AREAS[1]
    assert verdict(monkeypatch, "press return", [code, chat], app="com.microsoft.VSCode").action == "confirm"
    assert verdict(monkeypatch, "press return", [code, code], app="com.microsoft.VSCode").action == "allow"
    assert verdict(monkeypatch, "press return", [BODY, DOC], app="com.apple.Notes").action == "allow"


def test_the_editor_exemption_never_clears_another_floor(monkeypatch):
    send_button = el(1, "AXButton", "Send", 0, 0)
    assert verdict(monkeypatch, "press return", send_button, app="com.apple.Notes").action == "confirm"
    assert verdict(monkeypatch, "press return", None, app="com.apple.Notes").reason == "the focused element is unknown"
    # A typed line break still asks through the text rules.
    assert verdict(monkeypatch, 'type "milk\\neggs"', BODY, app="com.apple.Notes").action == "confirm"


# ------------------------------------------ the app a planned line goes to

NOTE = el(7, "AXTextArea", None, 4, 70)
LINK = el(8, "AXButton", "Open in Slack", 90, 70, w=30)
FOCUS = {"role": "AXTextArea", "title": ""}


def state(bundle=None, focus=FOCUS):
    s = dict(held=[], frontmost_app="FixtureApp", pointer={"x": 10, "y": 10}, ax_focus=focus)
    if bundle is not None:
        s["frontmost_bundle"] = bundle
    return s


NOTES_SCRIPT = ['click 20 78\ntype "milk"\npress return\ntype "eggs"\ndone "listed"\n']


def test_return_in_a_note_runs_when_the_client_names_notes(monkeypatch):
    ran, asked = run(
        monkeypatch,
        [NOTE],
        NOTES_SCRIPT,
        task="List milk and eggs",
        decider="fake",
        risk=0.1,
        states=[state("com.apple.Notes")],
    )
    assert asked == []
    assert ran[:4] == ["click 20 78", 'type "milk"', "press return", 'type "eggs"']


@pytest.mark.parametrize(
    "states",
    [
        [state("com.tinyspeck.slackmacgap")],  # a chat app
        [state()],  # an older client: no bundle id
        [state("com.apple.Notes"), state()],  # Notes left the front (Private mode): unknown again
        [state("com.apple.Notes", focus=None)],  # no current focus report: the bundle is not trusted
    ],
    ids=["slack", "no-bundle", "notes-then-unknown", "no-focus-report"],
)
def test_return_in_a_note_asks_when_the_app_is_not_a_known_editor(monkeypatch, states):
    ran, asked = run(
        monkeypatch, [NOTE], NOTES_SCRIPT, task="List milk and eggs", decider="fake", risk=0.1, states=states
    )
    assert asked == [(2, "press return (the focused element is textarea, where Return may send)")]
    assert "press return" not in ran


def test_a_line_that_may_bring_another_app_forward_ends_the_exemption(monkeypatch):
    # A click on a button (it may open Slack) before the click into the text
    # area: the app at the Return is no longer known.
    ran, asked = run(
        monkeypatch,
        [NOTE, LINK],
        ['click 100 78\nclick 20 78\ntype "omw"\npress return\ndone "x"\n'],
        task="Write omw",
        decider="fake",
        risk=0.1,
        states=[state("com.apple.Notes")],
    )
    assert asked == [(3, "press return (the focused element is textarea, where Return may send)")]
    assert "press return" not in ran


@pytest.mark.parametrize(
    "script, before",
    [
        # Review round 2: a scroll over another app's window (Slack behind
        # Notes) makes the Mac client's Background keys go there.
        ['click 20 78\nscroll 110 10 0 3\npress return\ndone "x"\n', 2],
        ['click 20 78\nscroll 110 10 0 3\ntype "hi"\npress return\ndone "x"\n', 3],
        ['click 20 78\nmove 110 10\ntype "hi"\npress return\ndone "x"\n', 3],
    ],
    ids=["scroll-then-return", "scroll-type-return", "move-type-return"],
)
def test_a_scroll_or_move_over_another_window_ends_the_exemption(monkeypatch, script, before):
    ran, asked = run(
        monkeypatch, [NOTE], [script], task="List it", decider="fake", risk=0.1, states=[state("com.apple.Notes")]
    )
    assert asked == [(before, "press return (the focused element is textarea, where Return may send)")]
    assert "press return" not in ran


TWO_TURNS = ["scroll 110 10 0 3\n", 'press return\ndone "x"\n']


def test_a_report_from_before_the_last_command_never_lends_the_exemption(monkeypatch):
    # Review round 4 (R3-2): turn 1 scrolls over another window, turn 2
    # presses Return. The only report is from before the scroll: it names
    # Notes, but keys may go to the window scrolled over. Asks.
    ran, asked = run(
        monkeypatch,
        [NOTE],
        TWO_TURNS,
        task="List it",
        decider="fake",
        risk=0.1,
        states=[state("com.apple.Notes")],
        after={"scroll 110 10 0 3": None},
        step_done=0.0,
    )
    assert asked == [(1, "press return (the focused element is textarea, where Return may send)")]
    assert ran == ["scroll 110 10 0 3"]


def test_a_fresh_report_after_the_last_command_still_lends_it(monkeypatch):
    # The client reported again after the scroll ran, still Notes with the
    # text area focused: Return there types a new line.
    ran, asked = run(
        monkeypatch,
        [NOTE],
        TWO_TURNS,
        task="List it",
        decider="fake",
        risk=0.1,
        states=[state("com.apple.Notes")],
        after={"scroll 110 10 0 3": state("com.apple.Notes")},
        step_done=0.0,
    )
    assert ran[:2] == ["scroll 110 10 0 3", "press return"]  # turn 2's Return ran without asking
    # (A later turn repeats the Return with no report after it: that one asks.)
    assert not asked or asked[0][0] >= 2


def test_a_fresh_report_naming_another_app_asks(monkeypatch):
    ran, asked = run(
        monkeypatch,
        [NOTE],
        TWO_TURNS,
        task="List it",
        decider="fake",
        risk=0.1,
        states=[state("com.apple.Notes")],
        after={"scroll 110 10 0 3": state("com.tinyspeck.slackmacgap")},
        step_done=0.0,
    )
    assert len(asked) == 1 and "press return" not in ran


class Stub:
    def __init__(self, **kw):
        self.__dict__.update(kw)


@pytest.mark.parametrize(
    "target, mode, private, keeps",
    [
        ("Notes", "background", False, True),  # Background with a target: keys go to its pid
        ("Notes", "background", True, True),
        ("Notes", "drive", True, True),  # Private Drive: keys go to the target's pid
        ("Notes", "drive", False, False),  # Drive with Screen capture: a click can bring another app forward
        (None, "background", False, False),  # no target: keys go to the app last pointed at
        (None, "drive", False, False),
    ],
    ids=["background", "background-private", "private-drive", "drive-screen", "no-target", "drive-no-target"],
)
def test_clicks_keep_the_app_only_where_keys_go_to_the_targets_process(target, mode, private, keeps):
    s = Stub(target_app=target, mode=mode, private_capture=private)
    brain = Stub(executor=Stub(s=s))
    assert SessionBrain.clicks_keep_app(brain) is keeps
    # What that means for a click into the note: the exemption stays or ends.
    assert keeps_app(parse_line("click 20 78"), NOTE, None, frozenset(), keeps) is keeps


def test_the_cli_never_lets_a_click_keep_the_app():
    assert Brain.clicks_keep_app(Brain.__new__(Brain)) is False
    assert keeps_app(parse_line("click 20 78"), NOTE, None, frozenset()) is False  # the default


@pytest.mark.parametrize("hit, keeps", [(NOTE, True), ({}, True), (None, False), ("textarea", False)])
def test_a_scroll_keeps_the_app_only_on_an_element_dict(hit, keeps):
    # Pins `isinstance(hit, dict)`: an element of this turn's table, even an
    # empty one, is in this app; nothing, or anything else, is not.
    assert keeps_app(parse_line("scroll 1 1 0 3"), hit, None, frozenset()) is keeps


@pytest.mark.parametrize("name", ["Editor for terminal_output", "Editor for chat_panel"])
def test_an_underscore_separates_words_in_names(monkeypatch, name):
    assert verdict(
        monkeypatch, "press return", el(1, "AXTextArea", name, 0, 0), app="com.jetbrains.pycharm"
    ).action == ("confirm")


def test_a_scroll_over_the_note_itself_keeps_the_exemption(monkeypatch):
    ran, asked = run(
        monkeypatch,
        [NOTE],
        ['click 20 78\nscroll 20 78 0 3\ntype "milk"\npress return\ndone "x"\n'],
        task="List milk",
        decider="fake",
        risk=0.1,
        states=[state("com.apple.Notes")],
    )
    assert asked == [] and "press return" in ran


@pytest.mark.parametrize("name", ["Ask a question", "Write a post", "Message input", "Write something", "Post a reply"])
@pytest.mark.parametrize("app", ["com.apple.Notes", "com.microsoft.VSCode"])
def test_question_post_write_and_input_boxes_ask_in_editors(monkeypatch, name, app):
    assert verdict(monkeypatch, "press return", el(1, "AXTextArea", name, 0, 0), app=app).action == "confirm"


@pytest.mark.parametrize(
    "line, hit, focus, held, keeps",
    [
        ('type "x"', None, None, set(), True),
        ("move 1 1", NOTE, None, set(), True),  # onto a known element of this app
        ("scroll 1 1 0 3", NOTE, None, set(), True),
        ("scroll 1 1 0 3", LINK, None, set(), True),  # any element of this turn's table
        ("move 1 1", None, None, set(), False),  # over no known element: keys may follow it
        ("scroll 1 1 0 3", None, None, set(), False),
        ("click 1 1", NOTE, None, set(), True),
        ("click 1 1", LINK, None, set(), False),
        ("click 1 1", None, None, set(), False),  # no known element there
        ("press return", None, NOTE, set(), True),
        ("press return", None, LINK, set(), False),  # Return on a button may open anything
        ("press down", None, None, set(), False),
        ("press cmd+tab", None, NOTE, set(), False),
        ("press return", None, NOTE, {"cmd"}, False),
        ('type "x"', None, NOTE, {"cmd"}, False),
        ('open "Slack"', None, None, set(), False),
        ("hold cmd", None, None, set(), False),
    ],
)
def test_keeps_app(line, hit, focus, held, keeps):
    # A Background session with a target: clicks cannot move the keys there.
    assert keeps_app(parse_line(line), hit, focus, frozenset(held), clicks_keep_app=True) is keeps


class FakeFront:
    def __init__(self, front, bundles):
        self.front, self.bundles = front, bundles

    def front_pid(self):
        return self.front

    def bundle_id(self, pid):
        return self.bundles.get(pid)


@pytest.mark.parametrize(
    "front, refocus, app_client, expect",
    [
        (1, None, False, "com.apple.Notes"),
        (1, 1, False, "com.apple.Notes"),
        (2, 1, False, None),  # the terminal is in front, Notes would be brought back: not one app
        (None, 1, False, None),
        (3, None, False, None),  # bundle id unreadable
        (1, None, True, None),  # an app client: the client reports it, not this reader
    ],
)
def test_the_cli_reads_the_bundle_id_only_when_one_app_takes_the_keys(front, refocus, app_client, expect):
    brain = Brain.__new__(Brain)
    brain.front_app = FakeFront(front, {1: "com.apple.Notes", 2: "com.apple.Terminal"})
    brain._refocus_target = refocus
    brain.cfg = BrainConfig(app_client=app_client)
    assert asyncio.run(brain.front_bundle()) == expect
