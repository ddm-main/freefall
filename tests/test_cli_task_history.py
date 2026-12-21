"""One-shot CLI requests share a database, not a task's notes."""

from contextlib import closing

from freefall import cli
from freefall.providers.fake import FakeProvider
from freefall.tasks import TaskStore
from test_voice_local import _fake_capture


def run_request(monkeypatch, tmp_path, title, script, *, max_turns=3):
    _fake_capture(monkeypatch)
    planner = script if isinstance(script, FakeProvider) else FakeProvider(script=script)
    monkeypatch.setattr("freefall.providers.get_provider", lambda *_: planner)
    cfg = cli.Config(
        provider="fake:scripted",
        decider="fake",
        data_dir=str(tmp_path),
        runs_dir=str(tmp_path / "runs"),
        max_turns=max_turns,
    )
    monkeypatch.setattr(cli, "load_config", lambda *_: cfg)
    assert cli.main(["run", "--text", title, "--no-tap"]) == 0
    return [call["messages"][-1].content for call in planner.calls]


def test_new_request_never_uses_the_previous_task_for_notes(monkeypatch, tmp_path):
    run_request(monkeypatch, tmp_path, "first job", 'note "blue sample"\ndone "finished"\n')
    prompts = run_request(monkeypatch, tmp_path, "second job", 'note "green sample"\ndone "finished"\n')
    assert "blue sample" not in prompts[0] and "first job" not in prompts[0]
    assert "[active] second job" in prompts[0]
    with closing(TaskStore(tmp_path / "tasks.sqlite")) as store:
        assert [(t.title, t.status) for t in store.list()] == [("first job", "done"), ("second job", "done")]
        assert store.notes(1) == ["blue sample"]
        assert store.notes(2) == ["green sample"]


def test_another_cli_process_cannot_redirect_a_pending_note(monkeypatch, tmp_path):
    class Overlap(FakeProvider):
        async def stream(self, *args, **kwargs):
            if not self.calls:
                # Another CLI request starts while this one awaits its first response.
                with closing(TaskStore(tmp_path / "tasks.sqlite")) as other:
                    other.add("parallel job", activate=True)
                    other.note("parallel note")
            async for chunk in super().stream(*args, **kwargs):
                yield chunk

    planner = Overlap(script=['note "my note"\n', 'done "ok"\n'])
    prompts = run_request(monkeypatch, tmp_path, "my job", planner)
    assert "my note" in prompts[1] and "parallel note" not in prompts[1]
    with closing(TaskStore(tmp_path / "tasks.sqlite")) as store:
        assert store.notes(1) == ["my note"] and store.notes(2) == ["parallel note"]
        assert store.get(1).status == "done" and store.active().id == 2


def test_a_job_that_runs_during_startup_does_not_duplicate_the_request(monkeypatch, tmp_path):
    from freefall.brain import Brain

    run = Brain.run

    async def run_after_other_job(self, task):
        with closing(TaskStore(tmp_path / "tasks.sqlite")) as other:
            job = other.add("parallel job", activate=True)
            other.done(job.id)
        return await run(self, task)

    monkeypatch.setattr(Brain, "run", run_after_other_job)
    prompts = run_request(monkeypatch, tmp_path, "my job", 'done "ok"\n')
    assert "[active] my job" in prompts[0]
    with closing(TaskStore(tmp_path / "tasks.sqlite")) as store:
        assert [(t.title, t.status) for t in store.list()] == [("my job", "done"), ("parallel job", "done")]


def test_an_unfinished_task_can_be_explicitly_reactivated(monkeypatch, tmp_path):
    run_request(monkeypatch, tmp_path, "unfinished", 'note "old note"\n', max_turns=1)
    prompts = run_request(monkeypatch, tmp_path, "new job", ["task activate 1\n", 'note "follow up"\ndone "ok"\n'])
    assert "[queued] unfinished" in prompts[0] and "old note" not in prompts[0]
    assert "[active] unfinished" in prompts[1] and "old note" in prompts[1]
    with closing(TaskStore(tmp_path / "tasks.sqlite")) as store:
        assert store.active().id == 1 and store.get(2).status == "done"
        assert store.notes(1) == ["old note", "follow up"]


def test_explicit_task_done_does_not_load_all_notes_or_log_completion_twice(monkeypatch, tmp_path):
    with closing(TaskStore(tmp_path / "tasks.sqlite")) as store:
        previous = store.add("previous")
        store.note("old note")
        store.done(previous.id)
    prompts = run_request(monkeypatch, tmp_path, "new job", ["task done 2\n", 'done "finished"\n'])
    assert "old note" not in prompts[1]
    with closing(TaskStore(tmp_path / "tasks.sqlite")) as store:
        rows = store.db.execute("SELECT task_id FROM history WHERE kind='task_done' ORDER BY id").fetchall()
        assert rows == [(1,), (2,)]


def test_newly_active_task_gets_its_own_note(monkeypatch, tmp_path):
    script = 'task done 1\ntask add "follow up"\nnote "review later"\ndone "ok"\n'
    run_request(monkeypatch, tmp_path, "new job", script)
    with closing(TaskStore(tmp_path / "tasks.sqlite")) as store:
        assert store.active().title == "follow up"
        assert store.notes(1) == [] and store.notes(2) == ["review later"]
