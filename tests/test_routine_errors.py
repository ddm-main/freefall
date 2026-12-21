"""A routine set the brain refuses says which routine and why.

The client sends up to 32 named routines with `routines.set`. One malformed
entry used to refuse the whole set with "invalid named routine", naming no
entry: the user could not tell which of their routines broke, and all of them
stopped working.
"""

from __future__ import annotations

import pytest

from freefall.server.routines import catalog, match

PLAN = {"request": "search for Jev", "target": "FixtureApp", "steps": [{"action": "plan"}]}


def routine(name: str, plan: dict | None = None) -> dict:
    return {"name": name, "plan": dict(plan or PLAN)}


def refusal(data: dict) -> str:
    with pytest.raises(ValueError) as caught:
        catalog(data)
    return str(caught.value)


def test_a_good_set_loads_and_matches():
    routines = catalog({"routines": [routine("find Jev"), routine("open notes")]})
    assert sorted(routines) == ["find jev", "open notes"]
    assert match(routines, "run find Jev").request == "search for Jev"


def test_the_list_itself_is_named():
    message = refusal({})
    assert "routines" in message and "list" in message


def test_the_limit_says_how_many_arrived():
    message = refusal({"routines": [routine(f"r{i}") for i in range(33)]})
    assert "32" in message and "33" in message


def test_an_entry_that_is_not_an_object_is_numbered():
    message = refusal({"routines": [routine("ok"), "not a routine"]})
    assert "routine 2" in message


def test_an_entry_with_another_shape_names_the_fields():
    bad = routine("half")
    bad["extra"] = 1
    message = refusal({"routines": [routine("ok"), bad]})
    assert "routine 2" in message and "name" in message and "plan" in message


def test_a_bad_name_is_numbered_and_explained():
    message = refusal({"routines": [routine("   ")]})
    assert "routine 1" in message and "name" in message


def test_a_duplicate_names_the_name_and_both_entries():
    message = refusal({"routines": [routine("find Jev"), routine("find jev")]})
    assert "find jev" in message and "routine 2" in message and "routine 1" in message


def test_a_plan_missing_a_field_names_the_field():
    bad = dict(PLAN)
    del bad["steps"]
    message = refusal({"routines": [routine("ok"), routine("broken", bad)]})
    assert "routine 2" in message and "steps" in message


def test_a_plan_with_no_steps_says_the_range():
    message = refusal({"routines": [routine("broken", dict(PLAN, steps=[]))]})
    assert "routine 1" in message and "1-40" in message


def test_a_bad_step_names_the_routine_and_the_step():
    plan = dict(PLAN, steps=[{"action": "plan"}, {"action": "teleport"}])
    message = refusal({"routines": [routine("ok"), routine("broken", plan)]})
    assert "routine 2" in message and "step 2" in message and "teleport" in message


def test_a_step_with_an_extra_field_names_it():
    plan = dict(PLAN, steps=[{"action": "press", "role": "AXButton", "label": "Search", "extra": 1}])
    message = refusal({"routines": [routine("broken", plan)]})
    assert "routine 1" in message and "step 1" in message and "'extra'" in message


def test_a_request_that_cannot_be_replayed_names_the_field():
    plan = dict(PLAN, request="reset\x00the password")
    message = refusal({"routines": [routine("broken", plan)]})
    assert "routine 1" in message and "request" in message
