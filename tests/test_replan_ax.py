"""Refresh locally without more uploads: when the screen changes during a
turn, the brain reads the accessibility table the client sends for that
frame and asks a model about a stale plan only when the table changed."""

import asyncio

from freefall.decide.fake import FakeDecider
from freefall.elements import ElementStore
from freefall.types import Frame
from test_brain import DISPLAY, make

W, H = 1280, 831
EL = [
    {"n": 1, "role": "AXTextField", "placeholder": "Search", "x": 40, "y": 120, "w": 600, "h": 40},
    {"n": 2, "role": "AXButton", "title": "Search", "x": 660, "y": 120, "w": 120, "h": 40},
]
BANNER = [0, 700, W, 131]  # 12% of the frame: big enough to be asked about before


def _table(seq, table="e1", elements=EL):
    return {"table": table, "frame_seq": seq, "frame": [W, H], "elements": elements}


def _brain(decider=None):
    brain, provider, backend, d = make(['done "x"\n'], decider=decider)
    brain.elements = ElementStore()
    brain.elements.receive(_table(1))
    brain.table = brain.elements.latest
    brain.task = "search for Jev"  # set by run(); the watch puts it in its question
    return brain, d


def _frame(seq, t=1.0, windows=1, rect=BANNER):
    f = Frame(b"\xff\xd8" + bytes([seq]), W, H, t, display=DISPLAY, changed=True)
    f.seq = seq
    f.meta.update(changed_rect=rect, windows=windows)
    return f


def test_an_unchanged_table_means_no_upload():
    brain, _ = _brain()
    base = _frame(1, 0.0)

    async def go():
        brain.elements.receive({"table": "e1", "frame_seq": 2, "frame": [W, H], "unchanged": True})
        return await brain._same_elements(_frame(2), base)

    assert asyncio.run(go())


def test_a_new_table_with_the_same_contents_is_still_the_same():
    brain, _ = _brain()

    async def go():
        brain.elements.receive(_table(2, table="e2"))
        return await brain._same_elements(_frame(2), _frame(1, 0.0))

    assert asyncio.run(go())


def test_changed_elements_need_the_model():
    brain, _ = _brain()
    dialog = EL + [
        {"n": 3, "role": "AXButton", "title": "Delete", "dialog": "Delete it?", "x": 500, "y": 400, "w": 80, "h": 30}
    ]

    async def go():
        brain.elements.receive(_table(2, table="e2", elements=dialog))
        return await brain._same_elements(_frame(2), _frame(1, 0.0))

    assert not asyncio.run(go())


def test_a_changed_value_needs_the_model():
    brain, _ = _brain()
    typed = [dict(EL[0], value="something else"), EL[1]]

    async def go():
        brain.elements.receive(_table(2, table="e2", elements=typed))
        return await brain._same_elements(_frame(2), _frame(1, 0.0))

    assert not asyncio.run(go())


def test_when_it_cannot_tell_it_asks():
    async def go():
        brain, _ = _brain()
        no_read = await brain._same_elements(_frame(2), _frame(1, 0.0))  # no table for frame 2 yet
        brain.elements.receive({"table": "e1", "frame_seq": 3, "frame": [W, H], "unchanged": True})
        new_window = await brain._same_elements(_frame(3, windows=2), _frame(1, 0.0))
        brain.table = None  # full-screen sessions send no tables
        no_table = await brain._same_elements(_frame(3), _frame(1, 0.0))
        return no_read, new_window, no_table

    assert asyncio.run(go()) == (False, False, False)


def _watch(brain, tables, rects=(BANNER, BANNER, BANNER)):
    """Run the stale-plan watch while changed frames arrive (the banner by
    default), each followed by the client's table read for it."""

    async def go():
        brain._last_dispatch_t = None
        request_t = brain.clock.now()
        watch = asyncio.create_task(brain._replan_watch(request_t))
        for seq, table, rect in zip(range(2, 2 + len(tables)), tables, rects):
            await asyncio.sleep(0.12)
            brain.ring.push(_frame(seq, brain.clock.now(), rect=rect), seq=seq)
            brain.elements.receive(table)
        await asyncio.sleep(0.5)
        watch.cancel()
        await asyncio.gather(watch, return_exceptions=True)

    brain.ring.push(_frame(1, brain.clock.now(), rect=[0, 0, W, H]), seq=1)
    asyncio.run(go())


def _asked(decider):
    return [c for c in decider.calls if "needs_replan" in c["questions"]]


def _same(*seqs, table="e1"):
    return [{"table": table, "frame_seq": s, "frame": [W, H], "unchanged": True} for s in seqs]


def test_a_busy_banner_is_asked_about_once_then_sends_no_frame():
    """The first change in an area gets its frame asked about; the same area
    changing again with the table unchanged does not."""
    decider = FakeDecider({"risk": 0, "needs_replan": 0.05})
    brain, _ = _brain(decider)
    _watch(brain, _same(2, 3, 4))
    assert len(_asked(decider)) == 1 and brain.replans_skipped == 2


DIALOG = [440, 300, 400, 200]  # the middle of the window, away from the banner


def test_a_dialog_drawn_only_in_pixels_is_asked_about():
    """A canvas dialog (no accessibility roles) leaves the table as it was;
    it appears in a new area, so its frame goes to the model."""
    decider = FakeDecider({"risk": 0, "needs_replan": 0.05})
    brain, _ = _brain(decider)
    _watch(brain, _same(2, 3, 4, 5), rects=(BANNER, BANNER, DIALOG, BANNER))
    asked = _asked(decider)
    assert len(asked) == 2 and all(c["images"] == 1 for c in asked)  # the banner once, the dialog
    assert brain.replans_skipped == 2


def test_a_change_past_the_table_caps_is_asked_about():
    """A table cut at the element or node cap cannot show what changed past
    it: the same table, a change in a new area, so it asks."""
    decider = FakeDecider({"risk": 0, "needs_replan": 0.05})
    brain, _ = _brain(decider)
    _watch(brain, _same(2, 3), rects=([0, 0, W, 300], [0, 400, W, 300]))
    assert len(_asked(decider)) == 2 and brain.replans_skipped == 0


def test_the_same_contents_under_a_new_table_id_in_a_new_area_is_asked_about():
    decider = FakeDecider({"risk": 0, "needs_replan": 0.05})
    brain, _ = _brain(decider)
    _watch(brain, [_table(2, "e2"), _table(3, "e3")], rects=(BANNER, DIALOG))
    assert len(_asked(decider)) == 2 and brain.replans_skipped == 0


def test_another_apps_window_over_the_target_is_asked_about():
    """Another app's window is not in the target's window count or table:
    only the pixels change, in a new area."""
    decider = FakeDecider({"risk": 0, "needs_replan": 0.05})
    brain, _ = _brain(decider)
    _watch(brain, _same(2, 3, 4), rects=(BANNER, BANNER, [200, 100, 700, 500]))
    assert len(_asked(decider)) == 2 and brain.replans_skipped == 1


def test_no_changed_area_means_it_asks():
    decider = FakeDecider({"risk": 0, "needs_replan": 0.05})
    brain, _ = _brain(decider)
    _watch(brain, _same(2, 3), rects=(None, None))
    assert len(_asked(decider)) == 2 and brain.replans_skipped == 0


def test_a_dialog_that_opens_is_still_asked_about_with_its_frame():
    decider = FakeDecider({"risk": 0, "needs_replan": 0.05})
    brain, _ = _brain(decider)
    dialog = EL + [
        {"n": 3, "role": "AXButton", "title": "OK", "dialog": "Session expired", "x": 500, "y": 400, "w": 80, "h": 30}
    ]
    tables = [_table(2, "e2", dialog), _table(3, "e2", dialog), _table(4, "e2", dialog)]
    _watch(brain, tables)
    asked = [c for c in decider.calls if "needs_replan" in c["questions"]]
    assert asked and all(c["images"] == 1 for c in asked)
    assert brain.replans_skipped == 0
