"""Recording and resolving routine steps does not need a screen or a model."""

import json

import pytest

from freefall.commands import Command, parse_line
from freefall.elements import parse_table
from freefall.tasks.routines import MAX_STEPS, Recording, Routine

FIELD = dict(n=1, role="AXTextField", placeholder="Search", x=4, y=10, w=80, h=16)
BUTTON = dict(n=2, role="AXButton", title="Search", x=90, y=10, w=30, h=16)
SEND = dict(BUTTON, n=3, title="Send", y=60)


def table(*elements, seq=1, truncated=False):
    return parse_table(
        dict(table=f"table{seq}", frame_seq=seq, frame=[128, 96], elements=list(elements), truncated=truncated)
    )


def command(line, *elements):
    cmd = parse_line(line, width=128, height=96, elements=table(*elements))
    assert isinstance(cmd, Command)
    return cmd


def search():
    recording = Recording("search for Jev", "FixtureApp")
    recording.acknowledge(command('type #1 "Jev"', dict(FIELD, value="earlier query")))
    recording.acknowledge(command("press #2", BUTTON))
    return recording


def test_record_only_the_request_and_portable_references():
    plan = search().candidate("done")
    doc = plan.payload()
    assert doc["steps"] == [
        dict(action="type", role="AXTextField", label="Search", word=3),
        dict(action="press", role="AXButton", label="Search"),
    ]
    encoded = json.dumps(doc)
    assert encoded.count("Jev") == 1 and "earlier query" not in encoded and "#" not in encoded
    restored = Routine.read(json.loads(encoded))
    live = table(dict(FIELD, n=8), dict(BUTTON, n=7, x=30), seq=2)
    commands = [step.resolve(live, restored.request) for step in restored.steps]
    assert [cmd.raw for cmd in commands] == ['type #8 "Jev"', "press #7"]
    assert all(cmd.args["table"] == "table2" for cmd in commands)


@pytest.mark.parametrize("status", ["asked", "stopped", "error", "timeout", "unverified", "max_turns"])
def test_only_successful_nonempty_tasks_are_candidates(status):
    assert search().candidate(status) is None
    assert Recording("work", "FixtureApp").candidate("done") is None


@pytest.mark.parametrize(
    "live",
    [
        table(),
        table(dict(BUTTON, title="Find")),
        table(dict(BUTTON, role="AXTextField")),
        table(dict(BUTTON, enabled=False)),
        table(dict(BUTTON, dialog="Changed")),
        table(BUTTON, dict(BUTTON, n=7)),
        table(BUTTON, truncated=True),
    ],
)
def test_require_one_live_enabled_match(live):
    plan = search().candidate("done")
    assert plan.steps[1].resolve(live, plan.request) is None


def test_coordinate_click_uses_the_element_at_the_point_or_hands_off():
    rec = Recording("weekly report", "FixtureApp")
    rec.acknowledge(command("click 92 11"), hit=BUTTON)
    rec.acknowledge(command("click 5 80"))
    rec.acknowledge(command("press ctrl+a"))
    plan = rec.candidate("done")
    live = table(dict(BUTTON, n=9, x=3))
    assert plan.steps[0].resolve(live, plan.request).raw == "press #9"
    assert [step.payload() for step in plan.steps[1:]] == [{"action": "plan"}] * 2
    assert all(step.resolve(live, plan.request) is None for step in plan.steps[1:])


@pytest.mark.parametrize(
    "field",
    [dict(role="AXSecureTextField"), dict(placeholder="Password"), dict(help="Account PIN"), dict(dialog="Reset")],
)
def test_sensitive_typing_disqualifies_the_whole_task_and_cannot_replay(field):
    rec = search()
    rec.acknowledge(command('type #1 "Jev"', {**FIELD, **field}))
    assert rec.candidate("done") is None
    plan = search().candidate("done")
    assert plan.steps[0].resolve(table({**FIELD, **field}), plan.request) is None


def test_no_free_typing_unrequested_values_or_partial_overflow():
    for line in ('type "Jev"', 'type #1 "unrequested"'):
        rec = search()
        rec.acknowledge(command(line, FIELD))
        assert rec.candidate("done") is None
    rec = search()
    for _ in range(MAX_STEPS):
        rec.acknowledge(command("press #2", BUTTON))
    assert rec.candidate("done") is None


def test_no_credentials_in_the_original_request(monkeypatch):
    monkeypatch.setenv("FREEFALL_TEST_TOKEN", "synthetic-value")
    for text in ("reset the password", "search for synthetic-value"):
        rec = Recording(text, "FixtureApp")
        rec.acknowledge(command("press #2", BUTTON))
        assert rec.candidate("done") is None


@pytest.mark.parametrize(
    "change",
    [dict(action="open"), dict(word=True), dict(word=0), dict(word=9), dict(text="other"), dict(label="Password")],
)
def test_a_modified_file_cannot_supply_arbitrary_commands_or_typed_values(change):
    doc = search().candidate("done").payload()
    doc["steps"][0].update(change)
    with pytest.raises(ValueError):
        Routine.read(doc)


@pytest.mark.parametrize("line", ["rightclick 94 14", "double 94 14", "scroll 94 14 0 -1", "drag 94 14 110 90"])
def test_complex_gestures_keep_the_target_only_as_a_hint(line):
    rec = Recording("weekly report", "FixtureApp")
    rec.acknowledge(command(line), hit=BUTTON)
    plan = Routine.read(rec.candidate("done").payload())
    assert plan.steps[0].payload() == dict(action="plan", role="AXButton", label="Search")
    assert plan.steps[0].resolve(table(BUTTON), plan.request) is None


def test_even_an_element_type_tagged_as_dictation_cannot_enter_history():
    rec = search()
    cmd = command('type #1 "Jev"', FIELD)
    cmd.args["dictation_id"] = "fixture"
    rec.acknowledge(cmd)
    assert rec.candidate("done") is None
