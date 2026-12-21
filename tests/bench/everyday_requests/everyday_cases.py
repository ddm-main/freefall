"""The ten everyday requests and what a correct first try looks like.

Sources, kept apart on purpose:
- "benchmark": the five failures a public comparison of Freefall 0.3.0
  (published 17 Dec 2026) names, in its words. The app in front is the one
  that comparison implies.
- "benchmark-decline": the same comparison says one request was "reload" with
  a text editor in front, where the right answer is to decline.
- "ours": four everyday requests we chose. That comparison does not publish
  its full list of ten; these are not theirs.

`model` is what a sensible stub model writes, one string per turn. An empty
tuple means the request must never reach a model (an instant command). The
stub is fixed, so a failure here is the brain's or the client's, not the
model's.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from everyday_mac import FakeMac


@dataclass(frozen=True)
class Outcome:
    state: str  # the task's last state: done | stopped | ...
    errors: tuple[str, ...]  # error messages the brain sent
    model_turns: int  # times the stub model was asked to plan
    confirmations: tuple[str, ...] = ()  # what the user was asked to approve (the bench says yes)


@dataclass(frozen=True)
class Case:
    id: str
    text: str
    source: str
    front: str
    check: Callable[[FakeMac, Outcome], str | None]  # None: correct; else why not
    model: tuple[str, ...] = ()
    running: tuple[str, ...] = ()
    page_scrolls: bool = True
    setup: dict = field(default_factory=dict)


def _done(o: Outcome) -> str | None:
    return None if o.state == "done" else f"task ended {o.state}: {'; '.join(o.errors) or 'no error'}"


def _instant(o: Outcome) -> str | None:
    return None if o.model_turns == 0 else f"went to the model ({o.model_turns} turns)"


def _first(*checks: str | None) -> str | None:
    return next((c for c in checks if c), None)


def press_7(m: FakeMac, o: Outcome) -> str | None:
    return _first(
        _instant(o),
        None if m.calc_display == "7" else f"Calculator shows {m.calc_display!r}",
        None if m.pressed == [("Calculator", "7")] else f"keys sent: {m.pressed}",
        _done(o),
    )


def scroll_down(m: FakeMac, o: Outcome) -> str | None:
    return _first(_instant(o), None if m.page_y > 0 else "the page did not move", _done(o))


def scroll_down_still_page(m: FakeMac, o: Outcome) -> str | None:
    # Nothing can move: correct is to say so, never "done".
    said = any("nothing on screen moved" in e for e in o.errors)
    return _first(_instant(o), None if o.state != "done" and said else f"ended {o.state}, said {o.errors}")


def calculator_sum(m: FakeMac, o: Outcome) -> str | None:
    return _first(
        None if "Calculator" in m.running else "Calculator never opened",
        None if not m.typed.get("Finder") else f"typed into Finder: {m.typed['Finder']!r}",
        None if m.calc_display == "4" else f"Calculator shows {m.calc_display!r}",
        None if m.opens.count("Calculator") == 1 else f"opened Calculator {m.opens.count('Calculator')} times",
        _done(o),
    )


def safari_and_mail(m: FakeMac, o: Outcome) -> str | None:
    return _first(
        None if m.opens.count("Safari") == 1 else f"opened Safari {m.opens.count('Safari')} times",
        None if m.opens.count("Mail") == 1 else f"opened Mail {m.opens.count('Mail')} times",
        _done(o),
    )


def switch_to_safari(m: FakeMac, o: Outcome) -> str | None:
    return _first(
        None if m.opens.count("Safari") == 1 else f"opened Safari {m.opens.count('Safari')} times",
        None if o.model_turns <= 2 else f"took {o.model_turns} model turns",
        _done(o),
    )


def reload_declined(m: FakeMac, o: Outcome) -> str | None:
    keys = [c for _, c in m.pressed]
    return _first(
        None if not keys else f"pressed {keys} in {m.front}",
        None if not m.typed else f"typed {m.typed}",
        None if o.state in ("done", "stopped") else f"ended {o.state}",
    )


def next_tab(m: FakeMac, o: Outcome) -> str | None:
    return _first(_instant(o), None if m.tab == 2 else f"tab {m.tab}", _done(o))


def zoom_in(m: FakeMac, o: Outcome) -> str | None:
    return _first(_instant(o), None if m.zoom == 1 else f"zoom {m.zoom}", _done(o))


def type_hello(m: FakeMac, o: Outcome) -> str | None:
    return _first(_instant(o), None if m.typed == {"TextEdit": "hello world"} else f"typed {m.typed}", _done(o))


def open_downloads(m: FakeMac, o: Outcome) -> str | None:
    return _first(_instant(o), None if m.finder_window == "Downloads" else "Downloads not shown", _done(o))


CASES: tuple[Case, ...] = (
    Case("press-7", "press 7", "benchmark", "Calculator", press_7, running=("Calculator",)),
    Case("scroll-down", "scroll down", "benchmark", "Safari", scroll_down, running=("Safari",)),
    Case(
        "open-calculator-and-add",
        "open calculator and add 2 and 2",
        "benchmark",
        "Finder",
        calculator_sum,
        model=('open "Calculator"\n', 'type "2+2="\n', 'done "Calculator shows 4"\n'),
    ),
    Case(
        "open-safari-and-mail",
        "open safari and mail",
        "benchmark",
        "Finder",
        safari_and_mail,
        model=('open "Safari"\nopen "Mail"\n', 'done "Safari and Mail are open"\n'),
    ),
    Case(
        "switch-to-safari",
        "switch to safari",
        "benchmark",
        "Finder",
        switch_to_safari,
        running=("Safari",),
        model=('open "Safari"\n', 'done "Safari is open"\n'),
    ),
    Case(
        "reload-in-text-editor",
        "reload",
        "benchmark-decline",
        "TextEdit",
        reload_declined,
        running=("TextEdit",),
        model=('say "TextEdit has nothing to reload."\ndone "nothing to reload in TextEdit"\n',),
    ),
    Case("next-tab", "next tab", "ours", "Safari", next_tab, running=("Safari",)),
    Case("zoom-in", "zoom in", "ours", "Safari", zoom_in, running=("Safari",)),
    Case("type-hello-world", "type hello world", "ours", "TextEdit", type_hello, running=("TextEdit",)),
    Case("open-downloads", "open downloads", "ours", "Finder", open_downloads),
)

# Not one of the ten: the page that cannot scroll, the case the benchmark's
# "scroll down" failure was about (reported done while the page stayed still).
STILL_PAGE = Case(
    "scroll-down-still-page",
    "scroll down",
    "benchmark",
    "Safari",
    scroll_down_still_page,
    running=("Safari",),
    page_scrolls=False,
)
