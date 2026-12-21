"""Task reads should skip unrelated history."""

from contextlib import closing

from freefall.tasks import TaskStore


def test_session_notes_skip_unrelated_tasks():
    with closing(TaskStore()) as store:
        first = store.add("first")
        second = store.add("second")
        store.note_for(first.id, "first")
        for i in range(2000):
            store.note_for(second.id, str(i))
        store.note_for(None, "unassigned")

        # Interrupt a full scan well before it can visit all 2,000 unrelated rows.
        store.db.set_progress_handler(lambda: 1, 1000)
        assert store.notes(first.id) == ["first"]
        assert store.notes(second.id) == [str(i) for i in range(1990, 2000)]
        assert store.notes(second.id + 1) == []
        assert store.notes(limit=3) == ["1998", "1999", "unassigned"]


def test_summary_fetches_only_unfinished_tasks_in_id_order(tmp_path):
    with closing(TaskStore(tmp_path / "tasks.sqlite")) as store:
        finished = store.add("finished")
        queued = store.add("waiting")
        active = store.add("current", activate=True)
        store.done(finished.id)
        fetched = []

        def record_row(cursor, row):
            fetched.append(row)
            return row

        store.db.row_factory = record_row
        assert store.summary() == f"#{queued.id} [queued] waiting\n#{active.id} [active] current"
        assert len(fetched) == 2

        store.done(queued.id)
        store.done(active.id)
        fetched.clear()
        assert store.summary() == "none"
        assert not fetched
