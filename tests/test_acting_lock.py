"""One agent acts on this computer at a time (safety/acting.py, public #63
follow-up): a second live run refuses while another one holds the lock,
however it was started."""

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from freefall import cli
from freefall.safety import acting
from freefall.safety.acting import AgentActing

from test_brain import make

real_lock_path = acting.lock_path  # before the per-test fixture swaps it

HOLDER = """
import sys
from pathlib import Path
from freefall.safety import acting
acting.lock_path = lambda: Path(sys.argv[1])
with acting.acting():
    print("held", flush=True)
    sys.stdin.read()
"""


def test_a_second_holder_is_refused_and_the_lock_is_let_go():
    with acting.acting():
        with pytest.raises(AgentActing, match="Another Freefall agent is acting"):
            with acting.acting():
                pass
    with acting.acting():
        pass


def test_another_process_holds_it_until_it_dies():
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLDER, str(acting.lock_path())],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
    )
    try:
        assert holder.stdout.readline().strip() == "held"
        with pytest.raises(AgentActing):
            with acting.acting():
                pass
    finally:
        holder.kill()  # no clean exit: the OS lets go of the lock
        holder.wait(10)
    with acting.acting():
        pass


def test_the_lock_is_fixed_per_user_not_per_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert real_lock_path() == tmp_path / ".freefall" / "acting.lock"


def test_a_live_run_refuses_while_another_agent_acts():
    brain, _, backend, _ = make('click 10 10\ndone "x"\n', dry_run=False, app_response_timeout_s=0.01)
    with acting.acting():
        with pytest.raises(AgentActing):
            asyncio.run(brain.run("click it"))
    assert backend.posted == []


def test_a_live_run_holds_the_lock_while_it_acts():
    seen = []
    brain, _, _, _ = make('click 10 10\ndone "x"\n', dry_run=False, app_response_timeout_s=0.01)
    execute = brain.executor.execute

    async def check_then_execute(cmd, frame):
        try:
            with acting.acting():
                seen.append("free")
        except AgentActing:
            seen.append("held")
        return await execute(cmd, frame)

    brain.executor.execute = check_then_execute
    asyncio.run(brain.run("click it"))
    assert seen and set(seen) == {"held"}, seen
    with acting.acting():
        pass  # let go once the run ended


@pytest.mark.parametrize("cfg", [{"dry_run": True}, {"dry_run": False, "guide": True}])
def test_dry_run_and_guide_do_not_take_it(cfg):
    brain, _, _, _ = make('done "x"\n', app_response_timeout_s=0.01, **cfg)
    with acting.acting():
        asyncio.run(brain.run("look"))


def test_an_unwritable_home_refuses_with_a_plain_message(tmp_path, monkeypatch, capsys):
    blocked = tmp_path / "not-a-folder"
    blocked.write_text("a file where the lock folder would go")
    monkeypatch.setattr(acting, "lock_path", lambda: blocked / acting.FILE_NAME)
    with pytest.raises(acting.LockUnavailable, match="cannot create its acting lock"):
        with acting.acting():
            pass

    async def refused(args, cfg):
        with acting.acting():
            pass

    monkeypatch.setattr(cli, "_run_async", refused)
    args = cli.build_parser().parse_args(["run", "--text", "x", "--provider", "fake:s"])
    assert cli.cmd_run(args) == 2
    err = capsys.readouterr().err
    assert "home folder is writable" in err and "Traceback" not in err


def test_insert_says_another_agent_is_acting():
    from test_server import client, send, until

    async def run():
        async with client("background") as (ws, s):
            with acting.acting():
                await send(ws, "answer.insert", text="hello")
                assert "acting on this computer" in (await until(ws, "error", code="agent_acting"))["message"]
                # The app still gets the insert error that closes its "Inserting" note.
                await until(ws, "error", code="insert")
                assert await asyncio.wait_for(s.job, 3) == []
                assert not s.acted

    asyncio.run(run())


def test_a_routine_replay_takes_it_before_it_dispatches():
    # A saved routine's replay dispatches lines itself, outside Brain.run.
    from types import SimpleNamespace

    from freefall.server import routines

    dispatched = []

    async def dispatch(*a):
        dispatched.append(a)

    brain = SimpleNamespace(acting=acting.acting, _dispatch=dispatch)
    with acting.acting():
        with pytest.raises(AgentActing):
            asyncio.run(routines.replay(brain, SimpleNamespace(request="x", steps=[])))
    assert dispatched == []


def test_the_cli_says_why_it_refused(monkeypatch, capsys):
    async def refused(args, cfg):
        raise AgentActing()

    monkeypatch.setattr(cli, "_run_async", refused)
    args = cli.build_parser().parse_args(["run", "--text", "x", "--provider", "fake:s"])
    assert cli.cmd_run(args) == 2
    assert "Another Freefall agent is acting" in capsys.readouterr().err
