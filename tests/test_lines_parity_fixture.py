"""The Rust line parser's parity fixture still says what this Python parser does.

clients/brain/lines/tests/fixtures/lines_cases.json holds the Python
parser's results for every line and streamed session of the test suite and
more; the Rust parser (clients/brain/lines/tests/parity.rs) must give the
same ones. This test runs each case through Python again, so a change to the
grammar fails here until the fixture is regenerated (dev repo: `make
parity-fixtures`) and the Rust parser follows. The code point sweeps depend
on the Unicode tables, so each code point is checked when this Python gives
it the category the fixture's Python (3.13, the brain the DMG ships) did.
"""

from __future__ import annotations

import json
import sys
import types
import unicodedata
from functools import lru_cache
from pathlib import Path

from brain_host import as_brain_host

from freefall import commands as c
from freefall import draw
from freefall.act import keys
from freefall.elements import ElementTable

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "clients/brain/lines/tests/fixtures/lines_cases.json"
SENTINEL = "⟦c⟧"
REPR_SENTINEL = "⟦r⟧"
ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ-_"


@lru_cache(maxsize=1)
def fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def elements_of(e):
    if e is None:
        return None
    items = {int(k): v for k, v in e["items"].items()}
    return items if e["table"] is None else ElementTable(e["table"], 0, 0, 0, items)


def table(i):
    return None if i is None else fixture()["tables"][i]


def out(p, e):
    if p is None:
        return None
    if isinstance(p, c.Command):
        o = {"verb": p.verb, "args": p.args, "raw": p.raw, "index": p.index, "source": p.source}
    else:
        o = {"rejected": True, "raw": p.raw, "reason": p.reason, "index": p.index}
    o = json.loads(json.dumps(o, ensure_ascii=False))
    a = o.get("args")
    if isinstance(a, dict) and "element" in a:
        assert a["element"] == e["items"][str(a["el"])] and a["table"] == e["table"]
        o["args"] = {**a, "element": "<el>", "table": "<table>"}
    return o


def host(monkeypatch, windows: bool) -> None:
    as_brain_host(monkeypatch, "windows" if windows else "macos")


def test_every_line_parses_the_same(monkeypatch):
    bad = []
    for case in sorted(fixture()["lines"], key=lambda x: x["k"]):
        host(monkeypatch, case["k"])
        e = table(case["e"])
        p = c.parse_line(case["l"], width=case["w"], height=case["h"], index=case["i"], elements=elements_of(e))
        if out(p, e) != case["o"]:
            bad.append(case["l"])
    assert not bad, f"{len(bad)} lines changed; regenerate the fixture: {bad[:5]}"
    assert len(fixture()["lines"]) > 5_000


def test_every_session_streams_the_same(monkeypatch):
    bad = []
    for s in fixture()["sessions"]:
        host(monkeypatch, s["k"])
        e = table(s["e"])
        p = c.LineParser(width=s["w"], height=s["h"], space=s["space"], elements=elements_of(e))
        got = [[out(x, e) for x in (p.feed(op[1]) if op[0] == "feed" else p.flush())] for op in s["ops"]]
        if got != s["results"] or p.prose != s["prose"] or p.count != s["count"]:
            bad.append(s["ops"])
    assert not bad, f"{len(bad)} sessions changed; regenerate the fixture: {bad[:3]}"


def test_key_names_are_the_same(monkeypatch):
    bad = []
    for kind, s, mac, win in fixture()["keys"]:
        for windows, want in ((False, mac), (True, win)):
            host(monkeypatch, windows)
            got = keys.normalize_key(s) if kind == "key" else keys.parse_combo(s)
            if got != want:
                bad.append((kind, s, windows))
    assert not bad, bad[:5]


def test_texts_are_the_same():
    for t in fixture()["texts"]:
        assert int(draw.asks_for_secret(t[0])) == t[1], t[0]
        assert draw.strip_links(t[0]) == (t[2] if len(t) > 2 else t[0]), t[0]


def _normalize(v, ch):
    if isinstance(v, str):
        esc = repr(ch)[1:-1]
        if esc != ch and ch not in esc:
            v = v.replace(esc, REPR_SENTINEL)
        return v.replace(ch, SENTINEL)
    if isinstance(v, list):
        return [_normalize(x, ch) for x in v]
    if isinstance(v, dict):
        return {k: _normalize(x, ch) for k, x in v.items()}
    return v


SAMPLE = {
    "table": "t1",
    "items": {
        "1": {"n": 1, "role": "AXTextField", "title": "Search", "x": 10, "y": 10, "w": 200, "h": 20},
        "2": {"n": 2, "role": "AXButton", "title": "Send", "x": 220, "y": 10, "w": 40, "h": 20},
        "3": {"n": 3, "role": "AXButton", "title": "Archive", "enabled": False, "x": 10, "y": 40, "w": 40, "h": 20},
        "4": {"n": 4, "role": "AXButton", "help": "Move to Trash", "x": 60, "y": 40, "w": 20, "h": 20},
        "5": {"n": 5, "role": "AXGroup", "x": 0, "y": 0, "w": 400, "h": 300},
    },
}


def _link_template(template: str) -> bool:
    return template.startswith('open "') and ("://" in template or "mailto:" in template)


def test_code_point_sweeps_are_unchanged(monkeypatch):
    host(monkeypatch, False)
    f = fixture()
    cps = [cp for a, b in f["domain"] for cp in range(a, b + 1)]
    cats = [f["categories"][2 * i : 2 * i + 2] for i in range(len(cps))]
    # Compare only the code points this Python reads as the fixture's did.
    checked = [(i, cp) for i, cp in enumerate(cps) if unicodedata.category(chr(cp)) == cats[i]]
    assert len(checked) > 0.95 * len(cps), "this Python reads too many code points differently"
    assert len(f["sweeps"]) >= 34
    t = elements_of(SAMPLE)
    for s in f["sweeps"]:
        w = s["width"]
        # urllib.parse changed within 3.13 (open links): only the generator's
        # Python reads the link templates as the fixture does.
        if _link_template(s["template"]) and sys.version_info < (3, 13, 15):
            continue
        for i, cp in checked:
            idx = 0
            for d in s["code"][i * w : (i + 1) * w]:
                idx = idx * 64 + ALPHABET.index(d)
            p = c.parse_line(s["template"].replace("{}", chr(cp)), width=1280, height=800, elements=t)
            got = json.dumps(_normalize(out(p, SAMPLE), chr(cp)), ensure_ascii=False, sort_keys=True)
            assert got == s["outs"][idx], (s["template"], hex(cp))


# ------------------------------------------------------------------ phase 2b: elements, events, budget


def _table_out(t) -> dict:
    return {
        "table": t.table,
        "seq": t.frame_seq,
        "w": t.width,
        "h": t.height,
        "trunc": t.truncated,
        "els": [[n, el] for n, el in t.elements.items()],
        "lines": t.lines(),
        "grid": t.lines("norm1000"),
        "few": t.lines("pixels", 3),
        "state": t.state_text(),
        "state2": t.state_text(2),
    }


def _jsonable(v):
    return json.loads(json.dumps(v, ensure_ascii=False))


def test_element_tables_and_stores_are_the_same():
    from freefall.elements import ElementStore, parse_table

    act = fixture()["act"]
    assert len(act["ax"]) >= 30
    for case in act["ax"]:
        try:
            got = _table_out(parse_table(case["in"]["d"]))
        except ValueError as e:
            got = {"error": str(e)}
        assert _jsonable(got) == case["out"], case["in"]
    for case in act["stores"]:
        s, got = ElementStore(), []
        for op in case["in"]["ops"]:
            r = None
            if op[0] == "receive":
                try:
                    s.receive(op[1])
                except ValueError as e:
                    r = str(e)
            elif op[0] == "put":
                f = op[1]
                s.put(ElementTable(f["table"], f["seq"], f["w"], f["h"], {n: el for n, el in f["els"]}, f["trunc"]))
            elif op[0] == "clear":
                s.clear()
            else:
                t = s.for_frame(op[1], op[2])
                r = None if t is None else t.table
            t = s.latest
            got.append([r, [None if t is None else [t.table, t.frame_seq, t.width, t.height, len(t)], s.received]])
        assert _jsonable(got) == case["out"], case["in"]


def test_event_plans_and_mappings_are_the_same(monkeypatch):
    from freefall.act import events
    from freefall.act.mapping import Mapping

    # The fixture holds a Mac brain's plans, as the Rust parser makes them. On
    # Windows the events are the same, but describe() names the virtual-key
    # code the Windows backend sends (cmd is 0x5b there, 0x37 on a Mac), and
    # key names read as on Windows; so read both as on a Mac, on any runner.
    host(monkeypatch, False)
    monkeypatch.setattr(events, "sys", types.SimpleNamespace(platform="darwin"))
    act = fixture()["act"]
    assert len(act["plans"]) >= 40
    fields = ("kind", "x", "y", "button", "click_state", "keycode", "key", "flags", "text", "dx", "dy", "ms")
    for case in act["plans"]:
        i = case["in"]
        held = events.HeldState(list(i["held"][0]), i["held"][1])
        m = None if i["m"] is None else Mapping(*i["m"])
        try:
            if i["verb"] == "<release_all>":
                evs = events.release_all(held)
            else:
                evs = events.plan_events(c.Command(i["verb"], dict(i["args"]), raw=""), m, held)
            got = {"events": [[getattr(e, f) for f in fields] for e in evs], "desc": [e.describe() for e in evs]}
        except ValueError as e:
            got = {"error": "ValueError", "message": str(e)}
        except (KeyError, TypeError, AttributeError):
            got = {"error": "invalid"}
        got["held"] = [held.keys, held.button, held.flags, held.describe()]
        assert _jsonable(got) == case["out"], i
    for case in act["maps"]:
        i = case["in"]
        r = getattr(Mapping(*i["m"]), i["op"])(*i["a"])
        assert (None if r is None else list(r)) == case["out"], i


def test_draw_budgets_are_the_same():
    act = fixture()["act"]
    for case in act["budgets"]:
        b = draw.DrawBudget(**case["in"]["init"])
        results = []
        for op in case["in"]["ops"]:
            if op[0] == "check":
                results.append(b.check(c.Command(op[1], dict(op[2]), raw=""), op[3]))
                continue
            if op[0] == "release":
                b.release(c.Command(op[1], dict(op[2]), raw=""))
            elif op[0] == "dismissed":
                b.dismissed(op[1])
            else:
                getattr(b, op[0])()
            results.append(None)
        state = [b.turn_count, b.turn_answers, sorted(b.kept), b.kept_anonymous, b.times]
        assert {"results": results, "state": state} == case["out"], case["in"]


def test_text_cleaning_roles_and_key_codes_are_the_same():
    from freefall.commands import element_role
    from freefall.elements import _clean_text

    f = fixture()
    act = f["act"]
    cps = [cp for a, b in f["domain"] for cp in range(a, b + 1)]
    roles = {cp: r for cp, r in act["roles"]}
    for i, cp in enumerate(cps):
        # Only the code points this Python reads as the fixture's did.
        if unicodedata.category(chr(cp)) != f["categories"][2 * i : 2 * i + 2]:
            continue
        ch = chr(cp)
        r = _clean_text("a" + ch + "b")
        assert {"a" + ch + "b": "0", "a b": "1", "ab": "2"}.get(r, "3") == act["clean"][i], hex(cp)
        assert element_role({"role": "AX" + ch + "Z"}) == roles.get(cp, ch + "z"), hex(cp)
    assert act["keys"] == {"codes": keys.KEY_CODES, "flags": keys.MODIFIER_FLAGS}
