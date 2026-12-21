"""Fourth review of the safety gate (on #73 at 63fd16b4), each
reproduced with the fake planner and a fake decider scoring every action
low. No real model is called.

N1 A Tab typed on one line, then Space, Return or spaced text on the next,
   pressed the next control: the planned focus stayed on the field.
N2 A run that ended with the mouse held let go wherever the pointer was.
N3 after_cmd was not capped at the commands the session sent.
Rust clients report text fields as "field": a click on one left focus unknown.
"orders" alone asked on every Orders nav link.
"SUBMİT" (Turkish dotted İ) stopped matching once text was casefolded.
"""

import pytest

from freefall.decide.local import risky

from test_gate_round3 import DELETE, FIELD, REPORT, SEARCH, el, lag, run

UNKNOWN = "(the focused element is unknown)"


# ------------------------------------------------ N1: a typed Tab drops the planned focus
@pytest.mark.parametrize(
    "script, asked_line",
    [
        ('type #3 "Jev"\ntype "\\t"\npress return\ndone "x"\n', "press return"),
        ('type #3 "Jev\\t"\npress space\ndone "x"\n', "press space"),
        ('type #3 "Jev\\t"\ntype "Bob Smith"\ndone "x"\n', 'type "Bob Smith"'),
    ],
)
def test_a_typed_tab_then_a_press_asks(monkeypatch, script, asked_line):
    ran, asked = run(monkeypatch, [SEARCH, DELETE], [script])
    assert asked == [f"{asked_line} {UNKNOWN}"], asked
    assert asked_line not in ran


def test_a_typed_tab_then_return_in_the_next_turn_asks_with_no_focus_report(monkeypatch):
    # The Rust clients never send a focus report.
    ran, asked = run(
        monkeypatch, [SEARCH, DELETE], ['type #3 "Jev\\t"\n', 'press return\ndone "x"\n'], step_done=0.0, delay_s=0.05
    )
    assert asked == [f"press return {UNKNOWN}"] and "press return" not in ran


def test_typing_without_a_tab_keeps_the_field_in_focus(monkeypatch):
    ran, asked = run(monkeypatch, [SEARCH], ['type #3 "Jev"\npress return\ndone "x"\n'])
    assert asked == [] and "press return" in ran


# ------------------------------------------------ N2: the run ends with the mouse held
SCRIPT_HELD = "move 10 72\nhold mouse\nmove 70 74\n"


@pytest.mark.parametrize(
    "script, step_done",
    [
        ([SCRIPT_HELD + 'done "dragged"\n'], 1.0),  # done, verified
        ([SCRIPT_HELD, 'done "x"\n'], 1.0),  # early done after the turn that held it
    ],
)
def test_a_run_ending_with_the_mouse_held_lets_go_where_it_went_down(monkeypatch, script, step_done):
    ran, asked = run(monkeypatch, [REPORT, DELETE], script, step_done=step_done)
    ran = [x for x in ran if not x.startswith("done ")]
    assert ran[:3] == ["move 10 72", "hold mouse", "move 70 74"]
    # Back to the press point before letting go: never released over Delete.
    assert ran[3:5] == ["move 10 72", "release mouse"], ran
    assert ran.count("release mouse") == 1


def test_a_repeat_guarded_run_still_lets_go_where_the_mouse_went_down(monkeypatch):
    # #86's repeat guard skips the third copy of a turn and ends the run as
    # stuck; it skips only MUTATING verbs, so the let-go lines still run.
    turns = [SCRIPT_HELD] + ["press a\n"] * 3
    ran, asked = run(monkeypatch, [REPORT, DELETE], turns, step_done=0.0)
    assert ran[:3] == ["move 10 72", "hold mouse", "move 70 74"]
    assert asked == [] and ran.count("press a") == 2, (asked, ran)  # the third copy was skipped
    assert ran[-2:] == ["move 10 72", "release mouse"], ran
    assert ran.count("release mouse") == 1


def test_a_run_that_released_the_mouse_itself_sends_nothing_more(monkeypatch):
    ran, asked = run(monkeypatch, [REPORT, DELETE], ['move 10 72\nhold mouse\nmove 20 72\nrelease mouse\ndone "x"\n'])
    assert [x for x in ran if not x.startswith("done ")] == ["move 10 72", "hold mouse", "move 20 72", "release mouse"]


# ------------------------------------------------ N3: after_cmd is capped
def test_a_report_naming_a_command_never_sent_is_ignored(monkeypatch):
    lag(monkeypatch)
    forged = dict(FIELD, after_cmd="c_999999999999")
    ran, asked = run(monkeypatch, [SEARCH], ['press return\ndone "x"\n'], focus=forged)
    assert asked == [f"press return {UNKNOWN}"] and "press return" not in ran


def test_a_report_naming_no_command_yet_counts(monkeypatch):
    lag(monkeypatch)
    ran, asked = run(monkeypatch, [SEARCH], ['press return\ndone "x"\n'], focus=FIELD)
    assert asked == [] and "press return" in ran


# ------------------------------------------------ Rust text fields
@pytest.mark.parametrize("role", ["field", "combobox"])
def test_a_click_on_a_rust_text_field_names_the_focus(monkeypatch, role):
    # A browser's address bar (its exact name): its Return loads, and the
    # named focus lets it run.
    bar = el(3, role, "Address and search bar", 2, 50, w=60)
    ran, asked = run(monkeypatch, [bar], ['click 10 54\ntype "Bob Smith"\npress return\ndone "x"\n'])
    assert asked == [] and "press return" in ran and 'type "Bob Smith"' in ran
    # A field only labelled "Search": Windows and Linux report no search role,
    # and a label is no proof, so it asks like a form field.
    search = el(3, role, "Search", 2, 50, w=60)
    ran, asked = run(monkeypatch, [search], ['click 10 54\ntype "Bob Smith"\npress return\ndone "x"\n'])
    assert asked == [f'press return (the focused element is {role} "Search", where Return may send)'], asked
    # A form field: the focus is named too (not unknown), and Return into it
    # may submit, so it asks whatever the score (dev #353).
    name = el(3, role, "Name", 2, 50, w=60)
    ran, asked = run(monkeypatch, [name], ['click 10 54\ntype "Bob Smith"\npress return\ndone "x"\n'])
    assert asked == [f'press return (the focused element is {role} "Name", where Return may send)'], asked
    assert 'type "Bob Smith"' in ran and "press return" not in ran


# ------------------------------------------------ "orders"
@pytest.mark.parametrize("text", ["Orders", "Your Orders", "Recent orders", "Order history"])
def test_orders_navigation_does_not_match(text):
    assert not risky(text), text


@pytest.mark.parametrize("text", ["Place the orders", "Place order", "placing your order", "Order now"])
def test_placing_an_order_still_matches(text):
    assert risky(text), text


# ------------------------------------------------ Turkish dotted I
@pytest.mark.parametrize("text", ["SUBMİT", "DELETE", "SİGN IN", "eliminación", "हटाएं", "Löschen"])
def test_combining_marks_do_not_hide_a_word(text):
    assert risky(text), text
